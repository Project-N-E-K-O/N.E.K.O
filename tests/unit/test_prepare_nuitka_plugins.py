from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from plugin.neko_plugin_cli.core.build_rules import _DEFAULT_EXCLUDE_DIR_NAMES
from plugin.neko_plugin_cli.git_env import REPOSITORY_ENV_VARS
from scripts.check_nuitka_dist import (
    _MARKETPLACE_ONLY_PLUGIN_IDS,
    _check_plugin_tool_python,
    _check_plugin_stage,
    _check_plugin_tomls,
    _plugin_manifest_id,
)
from scripts.prepare_nuitka_plugins import install_plugins, prepare_plugins, stage_agent_kit


def _write(path: Path, content: str = "runtime\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _clear_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in REPOSITORY_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def test_prepare_and_install_plugins_apply_neko_build_rules(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    plugin_dir = project_root / "plugin" / "plugins" / "demo_plugin"
    _write(project_root / "launcher.py", "print('launcher')\n")
    _write(plugin_dir / "plugin.toml", '[plugin]\nid = "demo_plugin"\n')
    _write(
        plugin_dir / "pyproject.toml",
        "\n".join(
            [
                "[project]",
                'name = "demo-plugin"',
                'version = "0.1.0"',
                "dependencies = []",
                "",
                "[tool.neko.build]",
                'exclude_dirs = ["tests", "local_logs"]',
                'exclude_files = ["README.md"]',
                'exclude = ["*.tmp"]',
                "",
            ]
        ),
    )
    _write(plugin_dir / "__init__.py")
    _write(plugin_dir / "runtime.py")
    _write(plugin_dir / "data layer" / "worker.py")
    _write(plugin_dir / "tests" / "__init__.py")
    _write(plugin_dir / "tests" / "test_runtime.py")
    _write(plugin_dir / ".github" / "workflows" / "verify.yml")
    _write(plugin_dir / "local_logs" / "private.txt")
    _write(plugin_dir / "README.md")
    _write(plugin_dir / "scratch.tmp")
    _write(plugin_dir / "store.db")
    _write(plugin_dir / "runtime.log")

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin/plugins"),
        stage_dir=Path("build/nuitka-plugins"),
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build_nuitka_launcher.py"),
    )

    stage_plugin = result.stage_dir / "demo_plugin"
    assert (stage_plugin / "runtime.py").is_file()
    assert (stage_plugin / "data layer" / "worker.py").is_file()
    assert not (stage_plugin / "tests").exists()
    assert not (stage_plugin / ".github").exists()
    assert not (stage_plugin / "local_logs").exists()
    assert not (stage_plugin / "README.md").exists()
    assert not (stage_plugin / "scratch.tmp").exists()
    assert not (stage_plugin / "store.db").exists()
    assert not (stage_plugin / "runtime.log").exists()

    generated = result.generated_launcher.read_text(encoding="utf-8")
    assert "--nofollow-import-to=plugin.plugins.demo_plugin.tests" in generated
    assert "plugin.plugins.demo_plugin.data layer" not in generated
    assert generated.endswith("print('launcher')\n")

    manifest = json.loads(
        (result.stage_dir.parent / "nuitka-plugin-stage.json").read_text(encoding="utf-8")
    )
    assert "demo_plugin/tests/" in manifest["excluded_paths"]
    assert "demo_plugin/.github/" in manifest["excluded_paths"]
    assert "plugin.plugins.demo_plugin.tests" in manifest["excluded_modules"]

    destination = project_root / "dist" / "Xiao8" / "plugin" / "plugins"
    _write(destination / "stale_plugin" / "plugin.toml")
    install_plugins(stage_dir=result.stage_dir, destination_dir=destination)

    assert not (destination / "stale_plugin").exists()
    assert (destination / "demo_plugin" / "runtime.py").is_file()
    assert not (destination / ".nuitka-stage.json").exists()


def test_prepare_skips_plugin_directory_missing_plugin_toml(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    plugins_root = project_root / "plugin" / "plugins"
    _write(project_root / "launcher.py")
    _write(plugins_root / "demo" / "plugin.toml", '[plugin]\nid = "demo"\n')
    _write(plugins_root / "demo" / "runtime.py")
    # A plugin dropped from the index leaves its __pycache__ behind; the husk
    # used to reach the payload and trip the dist gate at the end of the build.
    _write(plugins_root / "husk" / "__pycache__" / "runtime.pyc")

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin") / "plugins",
        stage_dir=Path("build") / "stage",
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build") / "launcher_gen.py",
    )

    assert result.plugin_dirs == ("demo",)
    assert not (result.stage_dir / "husk").exists()
    assert "husk/ (missing plugin.toml)" in result.skipped_entries


@pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
def test_prepare_skips_entries_absent_from_the_git_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_git_env(monkeypatch)
    project_root = tmp_path / "repo"
    plugins_root = project_root / "plugin" / "plugins"
    _write(project_root / "launcher.py")
    _write(plugins_root / "__init__.py")
    _write(plugins_root / "_shared" / "helper.py")
    _write(plugins_root / "demo" / "plugin.toml", '[plugin]\nid = "demo"\n')
    _write(plugins_root / "demo" / "runtime.py")
    # Complete, loadable and local-only: a private experiment, or a plugin that
    # moved to the marketplace.  Only the index separates it from a built-in.
    _write(plugins_root / "local_only" / "plugin.toml", '[plugin]\nid = "local_only"\n')
    _write(plugins_root / "local_only" / "runtime.py")
    _write(plugins_root / "scratch.txt")

    subprocess.run(["git", "init"], cwd=project_root, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "add",
            "launcher.py",
            "plugin/plugins/__init__.py",
            "plugin/plugins/_shared",
            "plugin/plugins/demo",
        ],
        cwd=project_root,
        check=True,
        capture_output=True,
    )

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin") / "plugins",
        stage_dir=Path("build") / "stage",
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build") / "launcher_gen.py",
    )

    assert result.plugin_dirs == ("_shared", "demo")
    assert not (result.stage_dir / "local_only").exists()
    assert not (result.stage_dir / "scratch.txt").exists()
    assert (result.stage_dir / "demo" / "runtime.py").is_file()
    assert (result.stage_dir / "_shared" / "helper.py").is_file()
    assert (result.stage_dir / "__init__.py").is_file()
    assert set(result.skipped_entries) == {
        "local_only/ (untracked by git)",
        "scratch.txt (untracked by git)",
    }
    manifest_path = result.stage_dir.parent / "nuitka-plugin-stage.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["skipped_entries"] == sorted(result.skipped_entries)


def test_prepare_keeps_shared_plugin_runtime_directory(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    _write(project_root / "launcher.py", "pass\n")
    _write(project_root / "plugin" / "plugins" / "__init__.py")
    _write(project_root / "plugin" / "plugins" / "_shared" / "__init__.py")
    _write(project_root / "plugin" / "plugins" / "_shared" / "helper.py")

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin/plugins"),
        stage_dir=Path("build/nuitka-plugins"),
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build_nuitka_launcher.py"),
    )

    assert result.plugin_dirs == ("_shared",)
    assert (result.stage_dir / "__init__.py").is_file()
    assert (result.stage_dir / "_shared" / "helper.py").is_file()


def test_prepare_preserves_allowed_bundled_napcat_launcher(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    _write(project_root / "launcher.py", "pass\n")
    plugin_dir = project_root / "plugin" / "plugins" / "qq_auto_reply"
    _write(plugin_dir / "plugin.toml", '[plugin]\nid = "qq_auto_reply"\n')
    _write(plugin_dir / "NapCat.Shell" / "launcher.bat", "@echo off\n")

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin/plugins"),
        stage_dir=Path("build/nuitka-plugins"),
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build_nuitka_launcher.py"),
    )

    assert (result.stage_dir / "qq_auto_reply" / "NapCat.Shell" / "launcher.bat").is_file()


def test_dist_check_matches_stage_and_allows_shared_directory(tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    dist_root = tmp_path / "dist"
    installed = dist_root / "plugin" / "plugins"
    _write(stage / "demo" / "plugin.toml")
    _write(stage / "demo" / "runtime.py")
    _write(stage / "_shared" / "helper.py")
    install_plugins(stage_dir=stage, destination_dir=installed)

    assert _check_plugin_tomls(dist_root) == []
    assert _check_plugin_stage(dist_root, stage) == []

    _write(installed / "demo" / "README.md")
    issues = _check_plugin_stage(dist_root, stage)
    assert len(issues) == 1
    assert "unstaged file" in issues[0]


@pytest.mark.parametrize("plugin_id", sorted(_MARKETPLACE_ONLY_PLUGIN_IDS))
def test_nuitka_dist_rejects_marketplace_only_plugin(
    tmp_path: Path,
    plugin_id: str,
) -> None:
    dist_root = tmp_path / "dist"
    _write(
        dist_root / "plugin" / "plugins" / "demo" / "plugin.toml",
        '[plugin]\nid = "demo"\n',
    )
    _write(
        dist_root / "plugin" / "plugins" / plugin_id / "plugin.toml",
        f'[plugin]\nid = "{plugin_id}"\n',
    )

    issues = _check_plugin_tomls(dist_root)

    assert issues == [
        f"marketplace-only plugin bundled: plugin/plugins/{plugin_id}"
    ]


@pytest.mark.parametrize("plugin_id", sorted(_MARKETPLACE_ONLY_PLUGIN_IDS))
def test_nuitka_dist_rejects_marketplace_only_manifest_id_after_directory_rename(
    tmp_path: Path,
    plugin_id: str,
) -> None:
    dist_root = tmp_path / "dist"
    renamed_dir = f"renamed_{plugin_id}"
    _write(
        dist_root / "plugin" / "plugins" / renamed_dir / "plugin.toml",
        f'[plugin]\nid = "{plugin_id}"\n',
    )

    assert _check_plugin_tomls(dist_root) == [
        f"marketplace-only plugin bundled: plugin/plugins/{renamed_dir}"
    ]


def test_marketplace_only_plugins_are_not_vendored_in_source_tree() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    plugins_root = repo_root / "plugin" / "plugins"

    assert not [
        plugin_dir.name
        for plugin_dir in sorted(path for path in plugins_root.iterdir() if path.is_dir())
        if plugin_dir.name in _MARKETPLACE_ONLY_PLUGIN_IDS
        or _plugin_manifest_id(plugin_dir / "plugin.toml")
        in _MARKETPLACE_ONLY_PLUGIN_IDS
    ]


def test_install_plugins_restores_previous_payload_when_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = tmp_path / "stage"
    destination = tmp_path / "dist" / "plugin" / "plugins"
    _write(stage / "demo" / "new.py", "new")
    _write(destination / "demo" / "old.py", "old")
    temporary = destination.with_name(destination.name + ".staging")
    original_replace = Path.replace

    def fail_new_payload(path: Path, target: Path) -> Path:
        if path == temporary:
            raise OSError("simulated interrupted replacement")
        return original_replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_new_payload)

    with pytest.raises(OSError, match="simulated interrupted replacement"):
        install_plugins(stage_dir=stage, destination_dir=destination)

    assert (destination / "demo" / "old.py").read_text(encoding="utf-8") == "old"
    assert not (destination / "demo" / "new.py").exists()


def test_desktop_workflows_use_filtered_plugin_stage() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    workflow_paths = (
        repo_root / ".github" / "workflows" / "build-desktop.yml",
        repo_root / ".github" / "workflows" / "build-desktop-linux.yml",
    )

    for workflow_path in workflow_paths:
        workflow = workflow_path.read_text(encoding="utf-8")
        workflow_lines = {line.strip() for line in workflow.splitlines()}
        assert "scripts/prepare_nuitka_plugins.py prepare" in workflow
        assert "build_nuitka_launcher.py" in workflow
        assert "scripts/prepare_nuitka_plugins.py install" in workflow
        assert "--plugin-stage build/nuitka-plugins" in workflow
        assert "--include-data-dir=plugin/plugins=plugin/plugins" not in workflow
        assert 'NUITKA_OPTS="$NUITKA_OPTS --nofollow-import-to=plugin.plugins"' not in workflow
        assert "set NUITKA_OPTS=%NUITKA_OPTS% --nofollow-import-to=plugin.plugins" not in workflow_lines


def test_desktop_workflows_bundle_the_staged_agent_kit() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    include_lines = (
        "--include-data-dir=plugin/neko_plugin_cli/agent_kit=plugin/neko_plugin_cli/agent_kit",
        "--include-data-dir=plugin/neko_plugin_cli/templates/agent_guides="
        "plugin/neko_plugin_cli/templates/agent_guides",
    )
    expectations = {
        ".github/workflows/build-desktop.yml": 2,  # unix and windows legs
        ".github/workflows/build-desktop-linux.yml": 1,
    }

    for relative, count in expectations.items():
        workflow = (repo_root / relative).read_text(encoding="utf-8")
        assert "scripts/prepare_nuitka_plugins.py prepare" in workflow
        for include_line in include_lines:
            assert workflow.count(include_line) == count


def test_stage_agent_kit_copies_authored_skill_without_caches(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    source = project_root / ".agent" / "skills" / "neko-plugin"
    _write(source / "SKILL.md", "skill\n")
    _write(source / "references" / "topic.md", "reference\n")
    _write(source / "__pycache__" / "junk.pyc", "cache\n")
    _write(source / ".DS_Store", "finder metadata\n")
    _write(source / "references" / ".topic.md.swp", "swap\n")
    staged_before = project_root / "plugin" / "neko_plugin_cli" / "agent_kit"
    _write(staged_before / "stale.md", "stale\n")

    destination = stage_agent_kit(project_root=project_root)

    assert destination == staged_before.resolve()
    assert (destination / "SKILL.md").read_text(encoding="utf-8") == "skill\n"
    assert (destination / "references" / "topic.md").is_file()
    assert not (destination / "stale.md").exists()
    assert not (destination / "__pycache__").exists()
    assert not (destination / ".DS_Store").exists()
    assert not (destination / "references" / ".topic.md.swp").exists()


def test_stage_agent_kit_requires_authored_source(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="agent kit source"):
        stage_agent_kit(project_root=tmp_path)


def test_prepare_helper_is_directly_executable_without_pythonpath(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    helper = repo_root / "scripts" / "prepare_nuitka_plugins.py"
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)

    completed = subprocess.run(
        [sys.executable, str(helper), "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "stage plugins and generate launcher" in completed.stdout


def test_prepare_drops_editor_directories_that_break_macos_codesign(tmp_path: Path) -> None:
    """codesign reads any dotted directory under MacOS/ as a nested bundle.

    A plugin that ships .vscode/ or .idea/ used to reach the staged payload
    verbatim, and `codesign --deep` then aborted the whole backend seal with
    "bundle format unrecognized, invalid, or unsuitable" — see the exclusion
    list in plugin/neko_plugin_cli/core/build_rules.py.
    """

    project_root = tmp_path / "repo"
    plugin_dir = project_root / "plugin" / "plugins" / "demo_plugin"
    _write(project_root / "launcher.py", "print('launcher')\n")
    _write(plugin_dir / "plugin.toml", '[plugin]\nid = "demo_plugin"\n')
    _write(plugin_dir / "__init__.py")
    _write(plugin_dir / "runtime.py")
    _write(plugin_dir / ".vscode" / "settings.json", "{}\n")
    _write(plugin_dir / ".vscode" / "tasks.json", "{}\n")
    _write(plugin_dir / ".idea" / "workspace.xml", "<project/>\n")

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin/plugins"),
        stage_dir=Path("build/nuitka-plugins"),
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build_nuitka_launcher.py"),
    )

    stage_plugin = result.stage_dir / "demo_plugin"
    assert (stage_plugin / "runtime.py").is_file()
    assert not (stage_plugin / ".vscode").exists()
    assert not (stage_plugin / ".idea").exists()

    # Nothing dotted may survive anywhere in the staged tree, whatever its depth.
    assert not [
        path
        for path in result.stage_dir.rglob("*")
        if path.is_dir() and "." in path.name
    ]


def test_no_bundled_plugin_ships_a_dotted_directory_besides_github() -> None:
    """Guard the real tree, not just the staging helper.

    build_rules only skips names it knows. A plugin adding some other dotted
    directory would sail past it and kill the mac build again, so pin the set
    of dotted directories that actually exist under plugin/plugins/.
    """

    repo_root = Path(__file__).resolve().parents[2]
    plugins_root = repo_root / "plugin" / "plugins"
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", str(plugins_root)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )

    offenders = sorted(
        {
            part
            for entry in listed.stdout.split("\0")
            if entry
            for part in Path(entry).parts[:-1]
            if "." in part
        }
        - set(_DEFAULT_EXCLUDE_DIR_NAMES)
    )

    assert not offenders, (
        "dotted directories under plugin/plugins/ break `codesign --deep` on the "
        f"macOS backend bundle; add them to _DEFAULT_EXCLUDE_DIR_NAMES: {offenders}"
    )


_LISTED_URL = (
    "https://releases.astral.sh/github/python-build-standalone/releases/download/20260101/cpython.tar.gz"
)


@pytest.mark.parametrize(
    ("listed_version", "url", "expect_issue"),
    [
        (".".join(map(str, sys.version_info[:3])), _LISTED_URL, False),
        ("3.0.0", _LISTED_URL, True),
        # A host the runtime cannot map to GitHub would bypass the download routes.
        (".".join(map(str, sys.version_info[:3])), "https://example.com/cpython.tar.gz", True),
        (".".join(map(str, sys.version_info[:3])), None, True),
    ],
)
def test_dist_check_requires_pinned_uv_to_list_build_python(
    monkeypatch: pytest.MonkeyPatch, listed_version: str, url: str | None, expect_issue: bool,
) -> None:
    from plugin.server.infrastructure import plugin_tool_runtime as tools

    calls: list[list[str]] = []

    def run(command, **kwargs):
        calls.append(command)
        payload = [{"implementation": "cpython", "version": listed_version, "url": url}]
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    monkeypatch.setattr(shutil, "which", lambda name: "/fake/uv" if name == "uv" else None)
    monkeypatch.setattr(subprocess, "run", run)

    issues = _check_plugin_tool_python()

    assert bool(issues) is expect_issue
    assert calls and f"uv=={tools.pinned_uv_version()}" in calls[0]
    assert tools.packaged_python_request() in calls[0]
    assert "--show-urls" in calls[0]


def test_dist_check_skips_python_download_check_without_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: pytest.fail("uv must not run"),
    )

    assert _check_plugin_tool_python() == []


@pytest.mark.parametrize(
    "outcome",
    [OSError("uv vanished"), subprocess.CompletedProcess([], 2, "", "error: network unreachable"),
     subprocess.CompletedProcess([], 0, "not json", "")],
)
def test_dist_check_only_warns_when_the_download_list_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, outcome,
) -> None:
    def run(command, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(shutil, "which", lambda name: "/fake/uv" if name == "uv" else None)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("scripts.check_nuitka_dist._pypi_lacks_uv_release", lambda _version: False)

    assert _check_plugin_tool_python() == []


def test_dist_check_fails_when_the_pinned_uv_is_not_on_pypi(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error
    import urllib.request

    def urlopen(url, **_kwargs):
        raise urllib.error.HTTPError(url, 404, "Not Found", None, io.BytesIO(b'{"message": "Not Found"}'))

    monkeypatch.setattr(shutil, "which", lambda name: "/fake/uv" if name == "uv" else None)
    monkeypatch.setattr(
        subprocess, "run", lambda command, **_kwargs: subprocess.CompletedProcess(command, 2, "", "error: not found"),
    )
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    issues = _check_plugin_tool_python()
    assert len(issues) == 1 and "not published" in issues[0]


@pytest.mark.parametrize("failure", ["unreachable", "server_error", "proxy_404", "empty_404"])
def test_dist_check_warns_when_pypi_cannot_answer(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    import urllib.error
    import urllib.request

    def urlopen(url, **_kwargs):
        if failure == "unreachable":
            raise urllib.error.URLError("network unreachable")
        if failure == "proxy_404":
            # A proxy in front of the build machine answering with its own page.
            raise urllib.error.HTTPError(url, 404, "Not Found", None, io.BytesIO(b"<html>Not Found</html>"))
        if failure == "empty_404":
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        raise urllib.error.HTTPError(url, 503, "Unavailable", None, None)

    monkeypatch.setattr(shutil, "which", lambda name: "/fake/uv" if name == "uv" else None)
    monkeypatch.setattr(
        subprocess, "run", lambda command, **_kwargs: subprocess.CompletedProcess(command, 2, "", "error: offline"),
    )
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert _check_plugin_tool_python() == []


@pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
def test_prepare_excludes_untracked_secrets_inside_tracked_plugin_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_git_env(monkeypatch)
    project_root = tmp_path / "repo"
    plugins_root = project_root / "plugin" / "plugins"
    _write(project_root / "launcher.py", "print('launcher')\n")
    _write(plugins_root / "__init__.py")
    _write(plugins_root / "demo" / "plugin.toml", '[plugin]\nid = "demo"\n')
    _write(
        plugins_root / "demo" / "pyproject.toml",
        '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = []\n\n'
        '[tool.neko.build]\nexclude_dirs = ["tests"]\n',
    )
    _write(plugins_root / "demo" / "runtime.py", "VALUE = 1\n")
    _write(plugins_root / "demo" / "tests" / "test_demo.py", "def test_ok(): pass\n")

    # Untracked/gitignored secrets inside a tracked plugin directory must NOT be copied.
    _write(plugins_root / "demo" / ".env", "API_KEY=secret\n")
    _write(plugins_root / "demo" / "config" / "secrets.local.json", '{"token":"secret"}\n')
    _write(plugins_root / "demo" / "local_secrets.py", "API_KEY = 'secret'\n")
    _write(plugins_root / "demo" / "untracked" / "token.txt", "secret-token\n")
    _write(plugins_root / "demo" / "untracked" / "secret_mod.py", "TOKEN = 'secret'\n")
    _write(plugins_root / "demo" / "plugin.toml.lock", "lock\n")
    _write(project_root / ".gitignore", "*.local.json\n.env\n")

    subprocess.run(["git", "init"], cwd=project_root, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "add",
            "launcher.py",
            ".gitignore",
            "plugin/plugins/__init__.py",
            "plugin/plugins/demo/plugin.toml",
            "plugin/plugins/demo/pyproject.toml",
            "plugin/plugins/demo/runtime.py",
            "plugin/plugins/demo/tests/test_demo.py",
        ],
        cwd=project_root,
        check=True,
        capture_output=True,
    )

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin") / "plugins",
        stage_dir=Path("build") / "stage",
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build") / "launcher_gen.py",
    )

    staged_demo = result.stage_dir / "demo"
    assert (staged_demo / "runtime.py").is_file()
    assert not (staged_demo / ".env").exists()
    assert not (staged_demo / "config").exists()
    assert not (staged_demo / "local_secrets.py").exists()
    assert not (staged_demo / "untracked").exists()
    assert not (staged_demo / "plugin.toml.lock").exists()
    assert not (staged_demo / "tests").exists()
    assert "plugin.plugins.demo.tests" in result.excluded_modules
    assert "plugin.plugins.demo.local_secrets" in result.excluded_modules
    assert "plugin.plugins.demo.untracked" in result.excluded_modules
    launcher_text = result.generated_launcher.read_text(encoding="utf-8")
    assert "# nuitka-project: --nofollow-import-to=plugin.plugins.demo.local_secrets" in launcher_text
    assert "# nuitka-project: --nofollow-import-to=plugin.plugins.demo.untracked" in launcher_text


def test_prepare_non_git_fallback_excludes_sensitive_runtime_files(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    plugins_root = project_root / "plugin" / "plugins"
    plugin_dir = plugins_root / "demo"
    _write(project_root / "launcher.py", "print('launcher')\n")
    _write(plugins_root / "__init__.py", "")
    _write(plugins_root / ".env", "ROOT_SECRET=1\n")
    _write(plugins_root / "root.local.json", "{}\n")
    _write(plugin_dir / "plugin.toml", '[plugin]\nid = "demo"\n')
    _write(plugin_dir / "runtime.py", "VALUE = 1\n")
    _write(plugin_dir / ".env", "SECRET=1\n")
    _write(plugin_dir / ".env.prod", "SECRET=2\n")
    _write(plugin_dir / "inbox.json", "[]\n")
    _write(plugin_dir / "nested" / "dev.local.json", "{}\n")
    _write(plugin_dir / "plugin.toml.lock", "lock\n")
    _write(plugin_dir / "user_profile_cache.json", "{}\n")
    _write(plugin_dir / "certs" / "private.key", "key\n")
    _write(plugin_dir / "certs" / "cert.pem", "pem\n")

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin/plugins"),
        stage_dir=Path("build/nuitka-plugins"),
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build_nuitka_launcher.py"),
    )

    assert (result.stage_dir / "__init__.py").is_file()
    assert not (result.stage_dir / ".env").exists()
    assert not (result.stage_dir / "root.local.json").exists()
    assert ".env (sensitive non-git file)" in result.skipped_entries
    assert "root.local.json (sensitive non-git file)" in result.skipped_entries

    staged_demo = result.stage_dir / "demo"
    assert (staged_demo / "runtime.py").is_file()
    for secret_rel in (
        ".env",
        ".env.prod",
        "inbox.json",
        "nested/dev.local.json",
        "plugin.toml.lock",
        "user_profile_cache.json",
        "certs/private.key",
        "certs/cert.pem",
    ):
        assert not (staged_demo / secret_rel).exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
def test_prepare_untracked_collision_does_not_nofollow_tracked_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_git_env(monkeypatch)
    project_root = tmp_path / "repo"
    plugins_root = project_root / "plugin" / "plugins"
    _write(project_root / "launcher.py", "print('launcher')\n")
    _write(plugins_root / "__init__.py")
    _write(plugins_root / "demo" / "plugin.toml", '[plugin]\nid = "demo"\n')
    _write(plugins_root / "demo" / "runtime.py", "VALUE = 1\n")
    _write(plugins_root / "demo" / "cache.py", "CACHE = 1\n")
    _write(plugins_root / "demo" / "pkg" / "sub.py", "SUB = 1\n")

    # Non-Python runtime directories colliding in name with tracked modules
    # must not be staged, and must NOT add --nofollow-import-to directives that
    # suppress tracked modules or their parent packages.
    _write(plugins_root / "demo" / "cache" / "data.json", '{"ok": true}\n')
    _write(plugins_root / "demo" / "pkg" / "sub" / "state.json", '{"state": 1}\n')
    # Non-colliding untracked module must still be excluded from Nuitka.
    _write(plugins_root / "demo" / "scratch" / "secret.py", "TOKEN = 'secret'\n")

    subprocess.run(["git", "init"], cwd=project_root, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "add",
            "launcher.py",
            "plugin/plugins/__init__.py",
            "plugin/plugins/demo/plugin.toml",
            "plugin/plugins/demo/runtime.py",
            "plugin/plugins/demo/cache.py",
            "plugin/plugins/demo/pkg/sub.py",
        ],
        cwd=project_root,
        check=True,
        capture_output=True,
    )

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin") / "plugins",
        stage_dir=Path("build") / "stage",
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build") / "launcher_gen.py",
    )

    staged_demo = result.stage_dir / "demo"
    assert (staged_demo / "runtime.py").is_file()
    assert (staged_demo / "cache.py").is_file()
    assert (staged_demo / "pkg" / "sub.py").is_file()
    assert not (staged_demo / "cache").exists()
    assert not (staged_demo / "pkg" / "sub").exists()
    assert not (staged_demo / "scratch").exists()

    launcher_text = result.generated_launcher.read_text(encoding="utf-8")
    directive_lines = set(launcher_text.splitlines())
    assert "plugin.plugins.demo.scratch" in result.excluded_modules
    assert "# nuitka-project: --nofollow-import-to=plugin.plugins.demo.scratch" in directive_lines
    for protected in (
        "plugin.plugins.demo",
        "plugin.plugins.demo.cache",
        "plugin.plugins.demo.pkg",
        "plugin.plugins.demo.pkg.sub",
    ):
        assert protected not in result.excluded_modules
        assert f"# nuitka-project: --nofollow-import-to={protected}" not in directive_lines


@pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
@pytest.mark.parametrize(
    "colliding_rel",
    ["__init__.py", "pkg/__init__.py", "pkg.py", "cache/tmp.py"],
)
def test_prepare_rejects_untracked_python_colliding_with_tracked_module(
    tmp_path: Path, colliding_rel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_git_env(monkeypatch)
    project_root = tmp_path / "repo"
    plugins_root = project_root / "plugin" / "plugins"
    _write(project_root / "launcher.py", "print('launcher')\n")
    _write(plugins_root / "__init__.py")
    _write(plugins_root / "demo" / "plugin.toml", '[plugin]\nid = "demo"\n')
    _write(plugins_root / "demo" / "runtime.py", "VALUE = 1\n")
    _write(plugins_root / "demo" / "cache.py", "CACHE = 1\n")
    _write(plugins_root / "demo" / "pkg" / "sub.py", "SUB = 1\n")
    _write(plugins_root / "demo" / colliding_rel, "SECRET = 'leak'\n")

    subprocess.run(["git", "init"], cwd=project_root, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "add",
            "launcher.py",
            "plugin/plugins/__init__.py",
            "plugin/plugins/demo/plugin.toml",
            "plugin/plugins/demo/runtime.py",
            "plugin/plugins/demo/cache.py",
            "plugin/plugins/demo/pkg/sub.py",
        ],
        cwd=project_root,
        check=True,
        capture_output=True,
    )

    with pytest.raises(ValueError, match="untracked Python source collides") as excinfo:
        prepare_plugins(
            project_root=project_root,
            plugins_root=Path("plugin") / "plugins",
            stage_dir=Path("build") / "stage",
            source_launcher=Path("launcher.py"),
            generated_launcher=Path("build") / "launcher_gen.py",
        )

    assert f"demo/{colliding_rel}" in str(excinfo.value)


@pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
def test_prepare_rejects_untracked_init_even_when_excluded_by_include_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_git_env(monkeypatch)
    project_root = tmp_path / "repo"
    plugins_root = project_root / "plugin" / "plugins"
    _write(project_root / "launcher.py", "print('launcher')\n")
    _write(plugins_root / "__init__.py")
    _write(plugins_root / "demo" / "plugin.toml", '[plugin]\nid = "demo"\n')
    _write(
        plugins_root / "demo" / "pyproject.toml",
        '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = []\n\n'
        '[tool.neko.build]\ninclude = ["plugin.toml", "pyproject.toml", "runtime.py"]\n',
    )
    _write(plugins_root / "demo" / "runtime.py", "VALUE = 1\n")
    _write(plugins_root / "demo" / "__init__.py", "SECRET = 'leak'\n")

    subprocess.run(["git", "init"], cwd=project_root, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "add",
            "launcher.py",
            "plugin/plugins/__init__.py",
            "plugin/plugins/demo/plugin.toml",
            "plugin/plugins/demo/pyproject.toml",
            "plugin/plugins/demo/runtime.py",
        ],
        cwd=project_root,
        check=True,
        capture_output=True,
    )

    with pytest.raises(ValueError, match="untracked Python source collides") as excinfo:
        prepare_plugins(
            project_root=project_root,
            plugins_root=Path("plugin") / "plugins",
            stage_dir=Path("build") / "stage",
            source_launcher=Path("launcher.py"),
            generated_launcher=Path("build") / "launcher_gen.py",
        )

    assert "demo/__init__.py" in str(excinfo.value)


@pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
def test_prepare_build_rule_skipping_tracked_init_preserves_parent_package_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_git_env(monkeypatch)
    project_root = tmp_path / "repo"
    plugins_root = project_root / "plugin" / "plugins"
    _write(project_root / "launcher.py", "print('launcher')\n")
    _write(plugins_root / "__init__.py")
    _write(plugins_root / "demo" / "plugin.toml", '[plugin]\nid = "demo"\n')
    _write(
        plugins_root / "demo" / "pyproject.toml",
        '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = []\n\n'
        '[tool.neko.build]\ninclude = ["plugin.toml", "pyproject.toml", "runtime.py"]\n',
    )
    _write(plugins_root / "demo" / "__init__.py", "# package init\n")
    _write(plugins_root / "demo" / "runtime.py", "VALUE = 1\n")
    _write(plugins_root / "demo" / "tests" / "test_demo.py", "def test_ok(): pass\n")

    subprocess.run(["git", "init"], cwd=project_root, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "add",
            "launcher.py",
            "plugin/plugins/__init__.py",
            "plugin/plugins/demo/plugin.toml",
            "plugin/plugins/demo/pyproject.toml",
            "plugin/plugins/demo/__init__.py",
            "plugin/plugins/demo/runtime.py",
            "plugin/plugins/demo/tests/test_demo.py",
        ],
        cwd=project_root,
        check=True,
        capture_output=True,
    )

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin") / "plugins",
        stage_dir=Path("build") / "stage",
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build") / "launcher_gen.py",
    )

    staged_demo = result.stage_dir / "demo"
    assert (staged_demo / "runtime.py").is_file()
    assert not (staged_demo / "__init__.py").exists()
    assert not (staged_demo / "tests" / "test_demo.py").exists()
    assert "plugin.plugins.demo.tests.test_demo" in result.excluded_modules
    assert "plugin.plugins.demo" not in result.excluded_modules
    directive_lines = set(result.generated_launcher.read_text(encoding="utf-8").splitlines())
    assert "# nuitka-project: --nofollow-import-to=plugin.plugins.demo" not in directive_lines


@pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
def test_prepare_git_tracked_paths_ignores_inherited_git_repo_env_vars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_git_env(monkeypatch)
    project_root = tmp_path / "repo"
    plugins_root = project_root / "plugin" / "plugins"
    _write(project_root / "launcher.py", "print('launcher')\n")
    _write(plugins_root / "__init__.py")
    _write(plugins_root / "demo" / "plugin.toml", '[plugin]\nid = "demo"\n')
    _write(plugins_root / "demo" / "runtime.py", "VALUE = 1\n")
    _write(plugins_root / "demo" / "local_secret.py", "SECRET = 'leak'\n")

    subprocess.run(["git", "init"], cwd=project_root, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "add",
            "launcher.py",
            "plugin/plugins/__init__.py",
            "plugin/plugins/demo/plugin.toml",
            "plugin/plugins/demo/runtime.py",
        ],
        cwd=project_root,
        check=True,
        capture_output=True,
    )

    # Simulate a git hook or wrapper exporting repository-locating variables.
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "unrelated.git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "unrelated.index"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "unrelated-worktree"))

    result = prepare_plugins(
        project_root=project_root,
        plugins_root=Path("plugin") / "plugins",
        stage_dir=Path("build") / "stage",
        source_launcher=Path("launcher.py"),
        generated_launcher=Path("build") / "launcher_gen.py",
    )

    staged_demo = result.stage_dir / "demo"
    assert (staged_demo / "runtime.py").is_file()
    assert not (staged_demo / "local_secret.py").exists()
    assert "plugin.plugins.demo.local_secret" in result.excluded_modules
