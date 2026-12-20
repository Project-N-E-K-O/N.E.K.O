from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path, PureWindowsPath

import pytest

from plugin.neko_plugin_cli import cli as neko_plugin_cli
from plugin.neko_plugin_cli.commands import init_cmd, release_cmd, validate_cmd
from plugin.neko_plugin_cli.commands._resolve import parse_github_repository_remote
from plugin.neko_plugin_cli.commands.validate_cmd import validate_plugin_dir
from plugin.neko_plugin_cli.core.lint import RUFF_LINT_SPEC, ruff_command
from plugin.neko_plugin_cli.core.toml_utils import load_toml
from plugin.neko_plugin_cli.paths import CliDefaults
from plugin.neko_plugin_cli.templates import agent_kit
from plugin.neko_plugin_cli.templates.generator import (
    PluginSpec,
    generate_plugin,
    render_release_workflow,
    render_ruff_config,
    render_verify_workflow,
)

pytestmark = pytest.mark.plugin_unit


def _make_plugin_dir(tmp_path: Path, plugin_id: str = "cli_demo") -> Path:
    plugin_dir = tmp_path / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)

    (plugin_dir / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                f'id = "{plugin_id}"',
                'name = "CLI Demo"',
                'version = "0.0.1"',
                'type = "plugin"',
                f'entry = "plugin.plugins.{plugin_id}:DemoPlugin"',
                "",
                "[plugin.sdk]",
                'recommended = ">=0.1.0,<0.2.0"',
                'supported = ">=0.1.0,<0.3.0"',
                "",
                "[plugin_runtime]",
                "auto_start = false",
                "",
                f"[{plugin_id}]",
                'token = "demo"',
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (plugin_dir / "__init__.py").write_text(
        "from plugin.sdk.plugin import neko_plugin\n\n"
        "@neko_plugin\n"
        "class DemoPlugin: pass\n",
        encoding="utf-8",
    )
    return plugin_dir


def _commit_all(repo: Path) -> None:
    """Commit the scaffold: check --release rejects files CI would not check out."""
    for args in (
        ["add", "-A"],
        ["-c", "user.name=CLI Test", "-c", "user.email=cli@example.com", "commit", "-qm", "scaffold"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _tamper_package(package_path: Path, target_name: str) -> None:
    entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    with zipfile.ZipFile(package_path) as src:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == target_name:
                data += b"\n# tampered\n"
            entries.append((info, data))

    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info, data in entries:
            dst.writestr(info, data)


def _append_install_declaration(
    plugin_dir: Path,
    *,
    ui_i18n_dir: str = "i18n/ui",
    timeout: str = "600.0",
) -> None:
    (plugin_dir / "i18n" / "ui").mkdir(parents=True, exist_ok=True)
    manifest_path = plugin_dir / "plugin.toml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8")
        + "\n[plugin.install]\n"
        + "enabled = true\n"
        + f'ui_i18n_dir = "{ui_i18n_dir}"\n'
        + "tutorial_enabled = true\n"
        + "\n[plugin.install.kinds.rapidocr_models]\n"
        + 'entry_id = "cli_demo_download_rapidocr_models"\n'
        + 'label = "RapidOCR Models"\n'
        + 'queued_message = "RapidOCR model download queued"\n'
        + f"entry_timeout = {timeout}\n",
        encoding="utf-8",
    )


def _append_raw_install_declaration(plugin_dir: Path, declaration: str) -> None:
    (plugin_dir / "i18n" / "ui").mkdir(parents=True, exist_ok=True)
    manifest_path = plugin_dir / "plugin.toml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8")
        + "\n"
        + declaration.strip()
        + "\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("runner", "tampered", "extra_args"),
    [
        # In-process entry point with an intact package and a conflict policy.
        ("main", False, ["--on-conflict", "fail"]),
        # A tampered payload is refused before it is read (no hash error).
        ("main", True, []),
        # `python -m plugin.neko_plugin_cli` cannot bypass the refusal either.
        ("subprocess", False, []),
    ],
    ids=["intact", "tampered-payload", "python-m-subprocess"],
)
def test_cli_runtime_install_is_refused_without_writing_plugin_directories(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    runner: str,
    tampered: bool,
    extra_args: list[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    target_dir = tmp_path / "target"
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"

    assert neko_plugin_cli.main(["build", str(plugin_dir), "-t", str(target_dir)]) == 0
    package_path = target_dir / "cli_demo.neko-plugin"
    assert package_path.is_file()
    if tampered:
        _tamper_package(package_path, "payload/profiles/default.toml")
    capsys.readouterr()

    install_args = [
        "install",
        str(package_path),
        "--plugins-root",
        str(plugins_root),
        "--profiles-root",
        str(profiles_root),
        *extra_args,
    ]
    if runner == "subprocess":
        completed = subprocess.run(
            [sys.executable, "-m", "plugin.neko_plugin_cli", *install_args],
            cwd=Path(__file__).resolve().parents[3],
            check=False,
            capture_output=True,
            text=True,
        )
        exit_code, stderr = completed.returncode, completed.stderr
    else:
        exit_code = neko_plugin_cli.main(install_args)
        stderr = capsys.readouterr().err

    assert exit_code == 2
    assert "Plugin Center" in stderr
    assert "does not write plugin runtime directories" in stderr
    assert "payload hash mismatch" not in stderr
    # The built package is left alone; nothing is unpacked.
    assert package_path.is_file()
    assert not plugins_root.exists()
    assert not profiles_root.exists()


def test_cli_build_profile_prefers_config_example_over_legacy_manifest_config(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "config.example.toml").write_text(
        "[plugin_runtime]\n"
        "enabled = true\n"
        "auto_start = true\n"
        "\n"
        "[cli_demo]\n"
        'token = "portable-default"\n',
        encoding="utf-8",
    )
    package_path = tmp_path / "cli_demo.neko-plugin"

    assert neko_plugin_cli.main(["build", str(plugin_dir), "-o", str(package_path)]) == 0

    with zipfile.ZipFile(package_path) as archive:
        assert "payload/plugins/cli_demo/config.example.toml" in archive.namelist()
        profile = archive.read("payload/profiles/default.toml").decode("utf-8")
    assert "auto_start = true" in profile
    assert 'token = "portable-default"' in profile
    assert 'token = "demo"' not in profile


def test_cli_build_bundle_reports_package_shape(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first_plugin = _make_plugin_dir(tmp_path, plugin_id="bundle_cli_one")
    second_plugin = _make_plugin_dir(tmp_path, plugin_id="bundle_cli_two")
    target_dir = tmp_path / "target"

    exit_code = neko_plugin_cli.main(
        [
            "build",
            str(first_plugin),
            str(second_plugin),
            "-b",
            "--bundle-id",
            "bundle_cli_demo",
            "--target-dir",
            str(target_dir),
        ]
    )
    assert exit_code == 0

    package_path = target_dir / "bundle_cli_demo.neko-bundle"
    assert package_path.is_file()

    captured = capsys.readouterr()
    assert "package_type=bundle" in captured.out
    assert "plugin_count=2" in captured.out


def test_cli_build_multiple_plugins_without_bundle_builds_individual_packages(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first_plugin = _make_plugin_dir(tmp_path, plugin_id="multi_one")
    second_plugin = _make_plugin_dir(tmp_path, plugin_id="multi_two")
    target_dir = tmp_path / "target"

    exit_code = neko_plugin_cli.main(["build", str(first_plugin), str(second_plugin), "-t", str(target_dir)])

    assert exit_code == 0
    assert (target_dir / "multi_one.neko-plugin").is_file()
    assert (target_dir / "multi_two.neko-plugin").is_file()
    assert not list(target_dir.glob("*.neko-bundle"))
    captured = capsys.readouterr()
    assert "Completed: built=2, failed=0" in captured.out


def test_cli_build_out_does_not_create_unused_target_dir(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    package_path = tmp_path / "cli_demo.neko-plugin"
    unused_target = tmp_path / "unused-target"

    exit_code = neko_plugin_cli.main(["build", str(plugin_dir), "-o", str(package_path), "-t", str(unused_target)])

    assert exit_code == 0
    assert package_path.is_file()
    assert not unused_target.exists()


def test_cli_check_uses_new_label(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)

    exit_code = neko_plugin_cli.main(["check", str(plugin_dir)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "[OK] cli_demo: check found" in captured.out


def test_cli_check_release_uses_release_check_flow(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)

    exit_code = neko_plugin_cli.main(["check", str(plugin_dir), "--release", "--skip-tests"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "check --release blocked by validation errors" in captured.err


@pytest.mark.parametrize(
    "removed_command",
    [
        "add",
        "doctor",
        "inspect",
        "pack",
        "release-check",
        "unpack",
        "validate",
        "verify",
    ],
)
def test_cli_removed_commands_are_rejected(
    removed_command: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        neko_plugin_cli.main([removed_command, "cli_demo"])

    assert exc_info.value.code == 2
    captured = capsys.readouterr()
    assert f"invalid choice: '{removed_command}'" in captured.err


def test_cli_help_only_lists_supported_package_commands(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert neko_plugin_cli.main([]) == 1

    help_text = capsys.readouterr().out
    assert "neko-plugin sync <plugin>" in help_text
    assert "neko-plugin check -r <plugin>" in help_text
    assert "neko-plugin add " not in help_text
    assert "inspect" not in help_text
    assert "verify" not in help_text


def test_check_warns_when_builtin_source_directory_does_not_match_plugin_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_root = tmp_path / "plugin"
    plugins_root = plugin_root / "plugins"
    plugin_dir = _make_plugin_dir(plugins_root, "right_id")
    wrong_dir = plugins_root / "wrong_dir"
    plugin_dir.rename(wrong_dir)
    defaults = CliDefaults(
        plugin_root=plugin_root,
        target_dir=plugin_root / "neko_plugin_cli" / "target",
        plugins_root=plugins_root,
        profiles_root=plugin_root / ".neko-package-profiles",
    )
    monkeypatch.setattr(neko_plugin_cli, "resolve_default_paths", lambda: defaults)

    exit_code = neko_plugin_cli.main(["check", "wrong_dir"])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "plugin.id 'right_id' does not match directory name 'wrong_dir'" in output
    assert "plugin.id 'right_id' 与目录名 'wrong_dir' 不一致" in output
    assert "plugin.id 'right_id' がディレクトリ名 'wrong_dir' と一致しません" in output
    assert "将目录重命名为与插件 ID 相同的名称" in output


def test_check_allows_standalone_source_directory_name_to_differ_from_plugin_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path, "right_id")
    standalone_dir = tmp_path / "standalone_source"
    plugin_dir.rename(standalone_dir)
    plugin_root = tmp_path / "neko" / "plugin"
    defaults = CliDefaults(
        plugin_root=plugin_root,
        target_dir=plugin_root / "neko_plugin_cli" / "target",
        plugins_root=plugin_root / "plugins",
        profiles_root=plugin_root / ".neko-package-profiles",
    )
    monkeypatch.setattr(neko_plugin_cli, "resolve_default_paths", lambda: defaults)

    exit_code = neko_plugin_cli.main(["check", str(standalone_dir)])

    assert exit_code == 0
    assert "does not match directory name" not in capsys.readouterr().out


def test_validate_plugin_dir_reports_invalid_toml_without_crashing(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "bad_toml"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.toml").write_text("[plugin\n", encoding="utf-8")

    issues = validate_plugin_dir(plugin_dir)

    assert any(level == "error" and "plugin.toml could not be read" in message for level, message in issues)


def test_validate_plugin_dir_skips_dependency_sync_work_dirs(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    for name in (".vendor.backup-0a1b2c3d", ".vendor.staging-0a1b2c3d"):
        work_dir = plugin_dir / name
        work_dir.mkdir()
        (work_dir / "unparsable.py").write_text("def broken(:\n", encoding="utf-8")
    # A look-alike directory the plugin owns is still checked.
    own = plugin_dir / ".vendor.backup-notes"
    own.mkdir()
    (own / "own_broken.py").write_text("def broken(:\n", encoding="utf-8")

    issues = validate_plugin_dir(plugin_dir)

    assert not any("unparsable.py" in message for _level, message in issues)
    assert any("own_broken.py" in message for _level, message in issues)


def test_validate_does_not_descend_into_skipped_dirs(tmp_path: Path, monkeypatch) -> None:
    # A retained backup (or a venv) may hold a large tree or a mount: prune
    # it during the walk instead of enumerating it and filtering afterwards.
    from plugin.neko_plugin_cli.commands import validate_cmd

    plugin_dir = _make_plugin_dir(tmp_path)
    for name in (".vendor.backup-0a1b2c3d", "vendor", ".venv"):
        (plugin_dir / name / "deep").mkdir(parents=True)
    (plugin_dir / "pkg").mkdir()
    (plugin_dir / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    visited = []
    import os

    real_walk = os.walk

    def walk(top, *args, **kwargs):
        for entry in real_walk(top, *args, **kwargs):
            visited.append(Path(entry[0]).relative_to(plugin_dir))
            yield entry

    monkeypatch.setattr(os, "walk", walk)
    files = validate_cmd._plugin_python_files(plugin_dir)

    assert plugin_dir / "pkg" / "mod.py" in files
    assert Path("pkg") in visited
    assert not any(
        path.parts and path.parts[0] in {".vendor.backup-0a1b2c3d", "vendor", ".venv"}
        for path in visited
    )


def test_symlink_validation_prunes_the_excluded_root_directories(tmp_path, monkeypatch):
    import os
    from plugin.neko_plugin_cli.commands import validate_cmd

    for name in ("vendor", ".git"):
        (tmp_path / name / "deep").mkdir(parents=True)
    original = os.scandir

    def scan(path):
        assert Path(path) not in {tmp_path / "vendor", tmp_path / ".git"}
        return original(path)

    monkeypatch.setattr(os, "scandir", scan)
    issues = []
    validate_cmd._check_symlink_tree(tmp_path, issues)
    assert issues == []


def test_symlink_validation_keeps_links_found_before_a_scan_error(tmp_path, monkeypatch):
    from plugin.neko_plugin_cli.commands import validate_cmd

    try:
        (tmp_path / "linked").symlink_to(tmp_path.parent, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available here")
    # A denied directory is skipped; any other error (e.g. I/O on a network
    # share) stops the scan.
    broken = tmp_path / "zz_broken"
    broken.mkdir()
    real_scandir = os.scandir

    def scandir(path):
        if Path(path) == broken:
            raise OSError(5, "Input/output error", str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    issues = []
    validate_cmd._check_symlink_tree(tmp_path, issues)
    assert [severity for severity, _ in issues] == ["warning", "error"]
    assert issues[0][1].startswith("plugin source tree could not be scanned for links")
    assert issues[1] == ("error", "plugin source must not contain symbolic links: linked")


def test_symlink_validation_reports_a_windows_junction(tmp_path, monkeypatch):
    from plugin.neko_plugin_cli.commands import validate_cmd

    # A junction is a real directory to is_symlink() on Python 3.11; only
    # readlink reveals it, so fake readlink for this one directory.
    junction = tmp_path / "shared"
    (junction / "inner").mkdir(parents=True)
    real_readlink = os.readlink
    real_scandir = os.scandir

    def readlink(path, *args, **kwargs):
        if Path(path) == junction:
            return str(tmp_path.parent / "elsewhere")
        return real_readlink(path, *args, **kwargs)

    def scandir(path):
        # The scan must not walk through the junction into its target.
        assert Path(path) != junction
        return real_scandir(path)

    monkeypatch.setattr(os, "readlink", readlink)
    monkeypatch.setattr(os, "scandir", scandir)
    issues = []
    validate_cmd._check_symlink_tree(tmp_path, issues)
    assert issues == [("error", "plugin source must not contain symbolic links: shared")]


def test_validate_plugin_dir_knows_the_shared_table(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    manifest = plugin_dir / "plugin.toml"
    plain = manifest.read_text(encoding="utf-8")

    def issues_with(shared: str) -> list[str]:
        manifest.write_text(plain.replace("[plugin.sdk]", shared + "\n[plugin.sdk]"), encoding="utf-8")
        return [f"{level}: {message}" for level, message in validate_plugin_dir(plugin_dir) if "shared" in message]

    # As the documents say to write it: nothing to say about it.
    assert issues_with('[plugin.shared]\nreads = ["weather", "calendar"]\n') == []
    assert issues_with("[plugin.shared]\n") == []
    # One id without the brackets is what the plugin is run with, too.
    assert issues_with('[plugin.shared]\nreads = "weather"\n') == []
    assert issues_with('[plugin.shared]\nreads = ""\n') == ["error: [plugin.shared].reads[0] must be a non-empty string"]
    assert issues_with("[plugin.shared]\nreads = 5\n") == ["error: [plugin.shared].reads must be a list of strings"]
    assert issues_with('[plugin.shared]\nreads = ["weather", ""]\n') == [
        "error: [plugin.shared].reads[1] must be a non-empty string"
    ]
    (unknown,) = issues_with('[plugin.shared]\nreads = ["weather"]\nwrites = ["weather"]\n')
    assert unknown.startswith("warning:") and "[plugin.shared]" in unknown and "writes" in unknown


def test_validate_plugin_dir_accepts_install_declaration_and_i18n_directory(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    _append_install_declaration(plugin_dir)

    issues = validate_plugin_dir(plugin_dir)

    assert not any(level == "error" and "install" in message for level, message in issues)
    assert not any("[plugin].install is not a recognized" in message for _level, message in issues)


def test_validate_plugin_dir_accepts_missing_and_empty_disabled_install_declaration(
    tmp_path: Path,
) -> None:
    without_install = _make_plugin_dir(tmp_path / "without")
    assert not any(
        level == "error" and "install" in message
        for level, message in validate_plugin_dir(without_install)
    )

    disabled = _make_plugin_dir(tmp_path / "disabled")
    _append_raw_install_declaration(
        disabled,
        """
        [plugin.install]
        enabled = false
        """,
    )
    assert not any(
        level == "error" and "install" in message
        for level, message in validate_plugin_dir(disabled)
    )


@pytest.mark.parametrize(
    "declaration",
    [
        """
        [plugin.install]
        enabled = true
        unknown = true
        """,
        """
        [plugin.install]
        enabled = true
        [plugin.install.kinds.models]
        entry_id = "demo_install_models"
        label = "Models"
        queued_message = "Models queued"
        entry_timeout = 600.0
        unknown = true
        """,
    ],
)
def test_validate_plugin_dir_rejects_unknown_install_fields(
    tmp_path: Path,
    declaration: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    _append_raw_install_declaration(plugin_dir, declaration)

    issues = validate_plugin_dir(plugin_dir)

    assert any(
        level == "error" and "not a recognized plugin.toml field" in message
        for level, message in issues
    )


@pytest.mark.parametrize("kind", ["RapidOCR", "rapid-ocr", "1ocr"])
def test_validate_plugin_dir_rejects_noncanonical_install_kind(
    tmp_path: Path,
    kind: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    _append_raw_install_declaration(
        plugin_dir,
        f"""
        [plugin.install]
        enabled = true
        [plugin.install.kinds.{kind}]
        entry_id = "demo_install_models"
        label = "Models"
        queued_message = "Models queued"
        entry_timeout = 600.0
        """,
    )

    issues = validate_plugin_dir(plugin_dir)

    assert any(
        level == "error" and "must match ^[a-z][a-z0-9_]*$" in message
        for level, message in issues
    )


@pytest.mark.parametrize(
    "declaration",
    [
        """
        [plugin.install]
        tutorial_enabled = false
        """,
        """
        [plugin.install]
        enabled = "true"
        """,
        """
        [plugin.install]
        enabled = false
        tutorial_enabled = true
        """,
        """
        [plugin.install]
        enabled = false
        ui_i18n_dir = "i18n/ui"
        """,
        """
        [plugin.install]
        enabled = false
        [plugin.install.kinds.models]
        entry_id = "demo_install_models"
        label = "Models"
        queued_message = "Models queued"
        entry_timeout = 600.0
        """,
    ],
)
def test_validate_plugin_dir_rejects_invalid_or_contradictory_install_enablement(
    tmp_path: Path,
    declaration: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    _append_raw_install_declaration(plugin_dir, declaration)

    issues = validate_plugin_dir(plugin_dir)

    assert any(level == "error" and "install" in message for level, message in issues)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("entry_id", ""),
        ("entry_id", " padded"),
        ("label", ""),
        ("label", "padded "),
        ("queued_message", ""),
        ("queued_message", " padded "),
    ],
)
def test_validate_plugin_dir_rejects_empty_or_padded_install_text(
    tmp_path: Path,
    field: str,
    value: str,
) -> None:
    fields = {
        "entry_id": "demo_install_models",
        "label": "Models",
        "queued_message": "Models queued",
    }
    fields[field] = value
    plugin_dir = _make_plugin_dir(tmp_path)
    _append_raw_install_declaration(
        plugin_dir,
        "\n".join(
            [
                "[plugin.install]",
                "enabled = true",
                "[plugin.install.kinds.models]",
                f'entry_id = {json.dumps(fields["entry_id"])}',
                f'label = {json.dumps(fields["label"])}',
                f'queued_message = {json.dumps(fields["queued_message"])}',
                "entry_timeout = 600.0",
            ]
        ),
    )

    issues = validate_plugin_dir(plugin_dir)

    assert any(level == "error" and field in message for level, message in issues)


@pytest.mark.parametrize(
    "ui_i18n_dir",
    ["../outside", "/absolute/i18n", "missing-i18n", "linked-i18n"],
    ids=["parent-escape", "absolute", "missing-directory", "symlink-escape"],
)
def test_validate_plugin_dir_rejects_invalid_install_i18n_dir(
    tmp_path: Path,
    ui_i18n_dir: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    if ui_i18n_dir == "linked-i18n":
        # A directory inside the plugin that links outside of it.
        outside = tmp_path / "outside-i18n"
        outside.mkdir()
        try:
            (plugin_dir / ui_i18n_dir).symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"directory symlinks unavailable: {exc}")
    _append_install_declaration(plugin_dir, ui_i18n_dir=ui_i18n_dir)

    issues = validate_plugin_dir(plugin_dir)

    assert any(
        level == "error" and "ui_i18n_dir" in message
        for level, message in issues
    )


@pytest.mark.parametrize("timeout", ["true", "0", "-1", '"600"', "nan", "inf"])
def test_validate_plugin_dir_rejects_invalid_install_timeout(
    tmp_path: Path,
    timeout: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    _append_install_declaration(plugin_dir, timeout=timeout)

    issues = validate_plugin_dir(plugin_dir)

    assert any(
        level == "error" and "entry_timeout" in message
        for level, message in issues
    )


@pytest.mark.parametrize(
    ("config_example", "expected_error"),
    [
        # Unparseable TOML is reported, not raised.
        ("[plugin_runtime\n", "config.example.toml could not be read"),
        (
            '[plugin]\nid = "hijack"\n\n[plugin_runtime]\nenabled = true\n',
            "config.example.toml must not contain [plugin]",
        ),
        (
            "[plugin_runtime]\nenabled = true\ntimeout = 0\n",
            "[plugin_runtime].timeout must be > 0",
        ),
    ],
    ids=["invalid-toml", "plugin-identity", "runtime-field"],
)
def test_validate_plugin_dir_reports_config_example_errors(
    tmp_path: Path,
    config_example: str,
    expected_error: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "config.example.toml").write_text(config_example, encoding="utf-8")

    issues = validate_plugin_dir(plugin_dir)

    assert any(
        level == "error" and expected_error in message
        for level, message in issues
    )


def test_validate_plugin_dir_warns_without_rejecting_legacy_mixed_config(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)

    issues = validate_plugin_dir(plugin_dir)

    assert not any(level == "error" for level, _message in issues)
    assert any(
        level == "warning" and "move mutable defaults to config.example.toml" in message
        for level, message in issues
    )


def test_validate_plugin_dir_reports_invalid_utf8_optional_files(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / ".vscode").mkdir()
    (plugin_dir / ".vscode" / "settings.json").write_bytes(b"\xff")
    (plugin_dir / ".gitignore").write_bytes(b"\xff")

    issues = validate_plugin_dir(plugin_dir, strict=False)
    messages = [message for _level, message in issues]

    assert any(".vscode/settings.json is not valid UTF-8" in message for message in messages)
    assert any(".gitignore is not valid UTF-8" in message for message in messages)


def test_validate_plugin_dir_accepts_previous_plugin_ids(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    manifest_path = plugin_dir / "plugin.toml"
    manifest = manifest_path.read_text(encoding="utf-8")
    manifest_path.write_text(
        manifest.replace('name = "CLI Demo"', 'name = "CLI Demo"\nprevious_ids = ["legacy_cli_demo"]'),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir, strict=False)

    assert not any("previous_ids is not a recognized" in message for _level, message in issues)


@pytest.mark.parametrize(
    "declaration",
    [
        """
        [[plugin.entries]]
        id = "self_check"
        name = "Self Check"
        description = "Return plugin version and readiness"
        """,
        # Contract and display fields are recognized too.
        """
        [[plugin.entries]]
        id = "self_check"
        name = "Self Check"
        description = "Return plugin version and readiness"
        input_schema = { query = "string" }
        timeout = 30
        auto_start = true
        """,
    ],
    ids=["basic", "contract-and-display-fields"],
)
def test_validate_plugin_dir_accepts_declared_plugin_entries(tmp_path: Path, declaration: str) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    _append_raw_install_declaration(plugin_dir, declaration)

    issues = validate_plugin_dir(plugin_dir)

    assert not any(
        "[plugin].entries" in message and "is not a recognized" in message
        for _level, message in issues
    )


def test_validate_plugin_dir_accepts_empty_and_warns_keyed_entries(tmp_path: Path) -> None:
    empty = _make_plugin_dir(tmp_path / "empty")
    manifest_path = empty / "plugin.toml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace(
            "[plugin]\n",
            "[plugin]\nentries = []\n",
        ),
        encoding="utf-8",
    )

    empty_issues = validate_plugin_dir(empty)

    assert not any("[plugin].entries is not a recognized" in message for _level, message in empty_issues)
    assert not any(level == "error" and "entries" in message for level, message in empty_issues)

    keyed = _make_plugin_dir(tmp_path / "keyed")
    _append_raw_install_declaration(
        keyed,
        """
        [plugin.entries.self_check]
        name = "Self Check"
        description = "Return plugin version and readiness"
        """,
    )

    keyed_issues = validate_plugin_dir(keyed)

    assert not any("[plugin].entries is not a recognized" in message for _level, message in keyed_issues)
    assert not any("self_check is not a recognized" in message for _level, message in keyed_issues)
    assert not any(
        "[plugin].entries" in message and "is not a recognized" in message
        for _level, message in keyed_issues
    )
    assert not any(level == "error" and "entries" in message for level, message in keyed_issues)
    keyed_warnings = [
        message for level, message in keyed_issues
        if level == "warning" and message.startswith("[plugin].entries as a keyed table is not applied")
    ]
    assert len(keyed_warnings) == 1
    assert "[[plugin.entries]]" in keyed_warnings[0]
    assert "运行时不会生效" in keyed_warnings[0]
    assert "実行時に反映されず" in keyed_warnings[0]
    assert not any(
        "keyed table" in message for _level, message in empty_issues
    )


def test_validate_plugin_dir_rejects_scalar_entries(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    manifest_path = plugin_dir / "plugin.toml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace(
            "[plugin]\n",
            '[plugin]\nentries = "self_check"\n',
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    assert any(
        level == "error" and message.startswith("[plugin].entries must be a table or array of tables / ")
        and "必须是表或表数组" in message and "テーブルの配列" in message
        for level, message in issues
    )
    assert not any("[plugin].entries is not a recognized" in message for _level, message in issues)


def test_validate_plugin_dir_warns_unknown_entry_field(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    _append_raw_install_declaration(
        plugin_dir,
        """
        [[plugin.entries]]
        id = "self_check"
        not_a_field = true
        """,
    )

    issues = validate_plugin_dir(plugin_dir)

    assert ("warning", "[plugin].entries[0].not_a_field is not a recognized plugin.toml field") in issues
    assert not any("[plugin].entries is not a recognized" in message for _level, message in issues)


def test_validate_plugin_dir_accepts_string_entry_items(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    manifest_path = plugin_dir / "plugin.toml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace(
            "[plugin]\n",
            '[plugin]\nentries = ["self_check", "  "]\n',
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    assert not any(level == "error" and "[plugin].entries" in message for level, message in issues)
    assert not any("[plugin].entries[0]" in message for _level, message in issues)
    assert any(
        level == "warning" and message.startswith("[plugin].entries[1] is a blank entry id / ")
        for level, message in issues
    )


def test_validate_plugin_dir_rejects_non_table_non_string_entry_item(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    manifest_path = plugin_dir / "plugin.toml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8").replace(
            "[plugin]\n",
            '[plugin]\nentries = [3, ["self_check"]]\n',
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    for index in (0, 1):
        assert any(
            level == "error"
            and message.startswith(f"[plugin].entries[{index}] must be a table or entry id string / ")
            and "必须是表或入口 id 字符串" in message
            and "テーブルまたはエントリ id 文字列である必要があります" in message
            for level, message in issues
        )


def test_validate_plugin_dir_warns_when_entry_id_is_missing(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    _append_raw_install_declaration(
        plugin_dir,
        """
        [[plugin.entries]]
        name = "Missing id"
        description = "Skipped by the registry"

        [[plugin.entries]]
        id = "self_check"
        name = "Self Check"
        description = "Still validated"
        """,
    )

    issues = validate_plugin_dir(plugin_dir)

    assert any(
        level == "warning" and message.startswith("[plugin].entries[0].id is missing or blank / ")
        and "缺失或为空" in message and "未指定または空です" in message
        for level, message in issues
    )
    assert not any(level == "error" and "[plugin].entries" in message for level, message in issues)
    assert not any("[plugin].entries is not a recognized" in message for _level, message in issues)
    assert not any(
        "[plugin].entries[1]" in message and "is not a recognized" in message
        for _level, message in issues
    )


@pytest.mark.parametrize("keyed", [False, True])
@pytest.mark.parametrize("oversized", [False, True])
@pytest.mark.parametrize("dimension", ["entries", "fields", "field_name", "entry_key"])
def test_entry_validation_bounds(dimension: str, oversized: bool, keyed: bool) -> None:
    from plugin.neko_plugin_cli.commands import validate_cmd

    count = 1
    entry_id = "self_check"
    item = {"id": entry_id}
    if dimension == "entries":
        count = validate_cmd._PLUGIN_ENTRIES_MAX + int(oversized)
    elif dimension == "fields":
        item.update({f"unknown_{index}": True for index in range(
            validate_cmd._PLUGIN_ENTRY_FIELDS_MAX - 1 + int(oversized)
        )})
    elif dimension == "field_name":
        item["x" * (validate_cmd._PLUGIN_ENTRY_KEY_LENGTH_MAX + int(oversized))] = True
    elif dimension == "entry_key":
        entry_id = "x" * (validate_cmd._PLUGIN_ENTRY_KEY_LENGTH_MAX + int(oversized))
        item["id"] = entry_id

    entries = {entry_id: item} if keyed else [item] * count
    if keyed and dimension == "entries":
        entries = {str(index): item for index in range(count)}
    issues: list[tuple[str, str]] = []

    validate_cmd._check_entries(entries, issues)

    # List IDs are values, not diagnostic labels, and need no length bound.
    if oversized and (dimension != "entry_key" or keyed):
        assert len(issues) == 1
        level, message = issues[0]
        assert level == "error"
        assert len(message.split(" / ")) == 3
        assert len(message) < 400
    else:
        assert not any(level == "error" for level, _message in issues)


def test_entry_validation_does_not_stringify_nested_id() -> None:
    from plugin.neko_plugin_cli.commands.validate_cmd import _check_entries

    nested: object = "id"
    for _ in range(2000):
        nested = [nested]
    issues: list[tuple[str, str]] = []

    _check_entries([{"id": nested}], issues)

    assert issues == []


@pytest.mark.parametrize("entry_id", [None, "", "   ", False, 0, [], {}])
def test_entry_validation_warns_for_falsey_ids(entry_id: object) -> None:
    from plugin.neko_plugin_cli.commands.validate_cmd import _check_entries

    issues: list[tuple[str, str]] = []
    _check_entries([{"id": entry_id}], issues)

    assert len(issues) == 1
    level, message = issues[0]
    assert level == "warning"
    assert "is missing or blank" in message
    assert "缺失或为空" in message
    assert "未指定または空です" in message


def _entry_field_issues(item: dict[str, object], keyed: bool) -> list[tuple[str, str]]:
    from plugin.neko_plugin_cli.commands.validate_cmd import _check_entries

    issues: list[tuple[str, str]] = []
    if keyed:
        _check_entries({"run": item}, issues)
        prefix = "[plugin].entries.run."
    else:
        _check_entries([{"id": "run", **item}], issues)
        prefix = "[plugin].entries[0]."
    return [(level, message) for level, message in issues if message.startswith(prefix)]


@pytest.mark.parametrize("keyed", [False, True])
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, None),
        (False, None),
        ("false", "error"),
        ("no", "error"),
        ("yes", "error"),
        ("", "error"),
        (1, "error"),
        ("maybe", "error"),
    ],
)
@pytest.mark.parametrize("field", ["auto_start", "enabled", "dynamic", "model_validate", "quick_action"])
def test_entry_validation_checks_bool_fields(field: str, value: object, expected: str | None, keyed: bool) -> None:
    issues = _entry_field_issues({field: value}, keyed)

    if expected is None:
        assert issues == []
    else:
        assert [level for level, _message in issues] == [expected]
        assert f".{field}" in issues[0][1]
        if isinstance(value, str):
            assert "reads any non-empty string as true" in issues[0][1]


@pytest.mark.parametrize("keyed", [False, True])
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (30, []),
        (2.5, []),
        (0, []),
        ("30", ["warning"]),
        (-5, ["warning"]),
        ("-5", ["warning", "warning"]),
        ("thirty", ["error"]),
        (True, ["error"]),
        ([30], ["error"]),
        (float("nan"), ["error"]),
        (float("inf"), ["error"]),
        ("inf", ["error"]),
        (10**400, ["error"]),
        (str(10**400), ["error"]),
    ],
)
def test_entry_validation_checks_timeout(value: object, expected: list[str], keyed: bool) -> None:
    issues = _entry_field_issues({"timeout": value}, keyed)

    assert [level for level, _message in issues] == expected
    assert all(".timeout" in message for _level, message in issues)


def test_validate_plugin_dir_accepts_i18n_ui_surface_title(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "onboarding.md").write_text("Guide\n", encoding="utf-8")
    manifest_path = plugin_dir / "plugin.toml"
    manifest_path.write_text(
        manifest_path.read_text(encoding="utf-8")
        + "\n"
        + "[plugin.ui]\n"
        + "enabled = true\n"
        + "\n"
        + "[[plugin.ui.docs]]\n"
        + 'id = "onboarding"\n'
        + 'title = { "$i18n" = "docs.onboarding.title", default = "Onboarding" }\n'
        + 'entry = "onboarding.md"\n',
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    assert not any(
        level == "error" and "[plugin.ui].docs[0].title" in message
        for level, message in issues
    )


def test_validate_plugin_dir_ui_permissions_match_runtime(tmp_path: Path) -> None:
    from plugin.core.ui_manifest import PERMISSIONS

    def permission_warnings(permissions: list[str]) -> list[str]:
        manifest_path = plugin_dir / "plugin.toml"
        manifest_path.write_text(
            base_manifest
            + "\n"
            + "[plugin.ui]\n"
            + "enabled = true\n"
            + "\n"
            + "[[plugin.ui.panel]]\n"
            + 'id = "main"\n'
            + 'mode = "hosted-tsx"\n'
            + "permissions = "
            + json.dumps(permissions)
            + "\n",
            encoding="utf-8",
        )
        return [
            message
            for _level, message in validate_plugin_dir(plugin_dir)
            if "is not a recognized permission" in message
        ]

    plugin_dir = _make_plugin_dir(tmp_path)
    base_manifest = (plugin_dir / "plugin.toml").read_text(encoding="utf-8")

    # Every permission the runtime accepts (document:parse included) passes check.
    assert "document:parse" in PERMISSIONS
    assert permission_warnings(sorted(PERMISSIONS)) == []
    # The runtime strips surrounding whitespace before looking the name up.
    assert permission_warnings([" document:parse "]) == []
    # A blank entry gets only the existing non-empty error, not a second warning.
    assert permission_warnings([" "]) == []
    assert permission_warnings(["state:read", "files:write"]) == [
        "[plugin.ui].panel[0].permissions[1] is not a recognized permission: files:write"
    ]


@pytest.mark.parametrize("removed_type", ["script", "extension"])
def test_validate_plugin_dir_rejects_removed_plugin_types(
    tmp_path: Path,
    removed_type: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    plugin_toml_path = plugin_dir / "plugin.toml"
    plugin_toml_path.write_text(
        plugin_toml_path.read_text(encoding="utf-8").replace(
            'type = "plugin"',
            f'type = "{removed_type}"',
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    assert any(
        level == "error" and "[plugin].type must be one of" in message
        for level, message in issues
    )



def test_validate_plugin_dir_warns_for_each_literal_push_message_v1_keyword(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "__init__.py").write_text(
        """from plugin.sdk.plugin import neko_plugin

@neko_plugin
class DemoPlugin:
    def emit(self):
        self.ctx.push_message(
            message_type="proactive_notification",
            description="label",
            content="payload",
            binary_data=b"image",
            binary_url="https://example.test/image.png",
            mime="image/png",
            unsafe=True,
            fast_mode=True,
            delivery="proactive",
            reply=True,
        )
""",
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    warnings = [
        message
        for level, message in issues
        if level == "warning" and "push_message v1 keyword" in message
    ]
    expected_fields = {
        "message_type",
        "description",
        "content",
        "binary_data",
        "binary_url",
        "mime",
        "unsafe",
        "fast_mode",
        "delivery",
        "reply",
    }
    assert len(warnings) == len(expected_fields)
    for field in expected_fields:
        warning = next(message for message in warnings if f"'{field}'" in message)
        path, line, detail = warning.split(":", 2)
        assert path == "__init__.py"
        assert line.isdigit()
        assert "migrate to" in detail
        assert "will be removed in a later release" in detail
        assert "已弃用" in detail
        assert "非推奨" in detail


def test_validate_plugin_dir_warns_for_existing_style_push_message_call(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "__init__.py").write_text(
        """from plugin.sdk.plugin import neko_plugin

@neko_plugin
class DemoPlugin:
    def emit(self):
        self.ctx.push_message(source="demo", message_type="text", content="payload")
""",
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    warnings = [
        message
        for level, message in issues
        if level == "warning" and "push_message v1 keyword" in message
    ]
    assert len(warnings) == 2
    assert all(message.startswith("__init__.py:6:") for message in warnings)
    assert any("'message_type'" in message for message in warnings)
    assert any("'content'" in message for message in warnings)


def test_validate_plugin_dir_ignores_push_message_v2_and_inactive_legacy_defaults(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "__init__.py").write_text(
        """from plugin.sdk.plugin import neko_plugin

def push_message(*, visibility, ai_behavior, parts):
    return visibility, ai_behavior, parts

@neko_plugin
class DemoPlugin:
    def emit(self):
        push_message(visibility=["chat"], ai_behavior="blind", parts=[])
        self.ctx.push_message(
            visibility=["chat"],
            ai_behavior="blind",
            parts=[{"type": "text", "text": "payload"}],
            content=None,
            unsafe=False,
            fast_mode=False,
        )
""",
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    assert not any("push_message v1 keyword" in message for _level, message in issues)


def test_validate_plugin_dir_warns_for_dynamic_legacy_boolean_flags(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "__init__.py").write_text(
        """from plugin.sdk.plugin import neko_plugin

@neko_plugin
class DemoPlugin:
    def emit(self, enabled):
        self.ctx.push_message(parts=[], unsafe=enabled, fast_mode=enabled)
""",
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    warnings = [
        message
        for level, message in issues
        if level == "warning" and "push_message v1 keyword" in message
    ]
    assert len(warnings) == 2
    assert any("'unsafe'" in message for message in warnings)
    assert any("'fast_mode'" in message for message in warnings)


def test_validate_plugin_dir_ignores_unrelated_local_push_message_function(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "__init__.py").write_text(
        """def push_message(*, content):
    return content

push_message(content="not an SDK call")
""",
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    assert not any("push_message v1 keyword" in message for _level, message in issues)


def test_validate_plugin_dir_warns_for_legacy_positional_push_message_fields(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "__init__.py").write_text(
        """def emit(ctx):
    ctx.push_message(
        "demo", "text", "label", 5, "payload", None, None, {}, True, True
    )
""",
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir)

    warnings = [
        message
        for level, message in issues
        if level == "warning" and "push_message v1 keyword" in message
    ]
    assert len(warnings) == 5
    for field in ("message_type", "description", "content", "unsafe", "fast_mode"):
        assert any(f"'{field}'" in message for message in warnings)


@pytest.mark.parametrize("unsupported_scaffold_type", ["script", "extension"])
def test_init_rejects_removed_or_deprecated_scaffold_types(
    unsupported_scaffold_type: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        neko_plugin_cli.main(["init", "demo", "--type", unsupported_scaffold_type])

    assert exc_info.value.code == 2
    assert f"invalid choice: '{unsupported_scaffold_type}'" in capsys.readouterr().err


@pytest.mark.parametrize("unsupported_scaffold_type", ["script", "extension"])
def test_generator_rejects_removed_or_deprecated_scaffold_types(
    tmp_path: Path,
    unsupported_scaffold_type: str,
) -> None:
    target_dir = tmp_path / unsupported_scaffold_type

    with pytest.raises(ValueError) as exc_info:
        generate_plugin(
            PluginSpec(
                plugin_id="demo_plugin",
                plugin_type=unsupported_scaffold_type,
            ),
            target_dir,
            repo_root=tmp_path,
        )

    message = str(exc_info.value)
    assert "不支持" in message and "not supported" in message and "サポートされていません" in message
    assert not target_dir.exists()


def test_validate_plugin_dir_accepts_startup_failure_policy(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    plugin_toml_path = plugin_dir / "plugin.toml"
    plugin_toml_path.write_text(
        plugin_toml_path.read_text(encoding="utf-8").replace(
            "auto_start = false",
            "auto_start = false\nstartup_failure = \"warn\"\ntimeout = 1.5",
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir, strict=True)
    messages = [message for _level, message in issues]

    assert not any("[plugin_runtime].startup_failure is not a recognized" in message for message in messages)
    assert not any(level == "error" and "startup_failure" in message for level, message in issues)


def test_validate_plugin_dir_rejects_invalid_startup_failure_policy(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    plugin_toml_path = plugin_dir / "plugin.toml"
    plugin_toml_path.write_text(
        plugin_toml_path.read_text(encoding="utf-8").replace(
            "auto_start = false",
            "auto_start = false\nstartup_failure = \"strict\"",
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir, strict=True)

    assert any(
        level == "error" and "[plugin_runtime].startup_failure must be one of" in message
        for level, message in issues
    )


def test_validate_plugin_dir_rejects_non_positive_runtime_timeout(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    plugin_toml_path = plugin_dir / "plugin.toml"
    plugin_toml_path.write_text(
        plugin_toml_path.read_text(encoding="utf-8").replace(
            "auto_start = false",
            "auto_start = false\ntimeout = 0",
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir, strict=True)

    assert any(
        level == "error" and "[plugin_runtime].timeout must be > 0" in message
        for level, message in issues
    )


def test_validate_plugin_dir_rejects_too_large_runtime_timeout(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    plugin_toml_path = plugin_dir / "plugin.toml"
    plugin_toml_path.write_text(
        plugin_toml_path.read_text(encoding="utf-8").replace(
            "auto_start = false",
            "auto_start = false\ntimeout = 300.1",
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir, strict=True)

    assert any(
        level == "error" and "[plugin_runtime].timeout must be <= 300" in message
        for level, message in issues
    )


def test_validate_accepts_nested_module_under_canonical_plugin_package(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    nested_package = plugin_dir / "runtime"
    nested_package.mkdir()
    (plugin_dir / "__init__.py").replace(nested_package / "__init__.py")
    plugin_toml = plugin_dir / "plugin.toml"
    plugin_toml.write_text(
        plugin_toml.read_text(encoding="utf-8").replace(
            "plugin.plugins.cli_demo:DemoPlugin",
            "plugin.plugins.cli_demo.runtime:DemoPlugin",
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir, strict=True)

    assert not any(
        "plugin.entry should usually target" in message
        for _level, message in issues
    )
    assert not any(
        level == "error" and "plugin.entry" in message
        for level, message in issues
    )


@pytest.mark.parametrize("timeout_literal", ["nan", "inf", "-inf"])
def test_validate_plugin_dir_rejects_non_finite_runtime_timeout(
    tmp_path: Path,
    timeout_literal: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    plugin_toml_path = plugin_dir / "plugin.toml"
    plugin_toml_path.write_text(
        plugin_toml_path.read_text(encoding="utf-8").replace(
            "auto_start = false",
            f"auto_start = false\ntimeout = {timeout_literal}",
        ),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir, strict=True)

    assert any(
        level == "error" and "[plugin_runtime].timeout must be finite" in message
        for level, message in issues
    )


def test_init_uses_market_repository_name_and_keeps_plugin_id(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = neko_plugin_cli.main(
        [
            "init",
            "market_demo",
            "--output",
            str(tmp_path / "n.e.k.o_plugin_market_demo"),
        ]
    )

    repo_dir = tmp_path / "n.e.k.o_plugin_market_demo"
    assert exit_code == 0
    assert repo_dir.is_dir()
    assert not (tmp_path / "market_demo").exists()
    plugin_toml_text = (repo_dir / "plugin.toml").read_text(encoding="utf-8")
    config_example_text = (repo_dir / "config.example.toml").read_text(encoding="utf-8")
    assert 'id = "market_demo"' in plugin_toml_text
    assert 'entry = "plugin.plugins.market_demo:MarketDemoPlugin"' in plugin_toml_text
    assert "[plugin_runtime]" not in plugin_toml_text
    assert config_example_text == "[plugin_runtime]\nenabled = true\nauto_start = false\n"
    assert "store.db" in (repo_dir / ".gitignore").read_text(encoding="utf-8")
    assert (repo_dir / ".github" / "workflows" / "verify.yml").is_file()
    release_workflow = repo_dir / ".github" / "workflows" / "release.yml"
    assert release_workflow.is_file()
    release_workflow_text = release_workflow.read_text(encoding="utf-8")
    assert (
        "uses: Project-N-E-K-O/N.E.K.O/.github/workflows/"
        "plugin-market-release.yml@main"
    ) in release_workflow_text
    assert "plugin-id: market_demo" in release_workflow_text

    messages = [message for _level, message in validate_plugin_dir(repo_dir, strict=True)]
    assert not any("does not match directory name" in message for message in messages)
    assert not any("plugin.entry should usually start with" in message for message in messages)

    check_exit = neko_plugin_cli.main(["check", "market_demo", "--plugins-root", str(tmp_path)])
    assert check_exit == 0
    captured = capsys.readouterr()
    assert "n.e.k.o_plugin_market_demo" in captured.out
    assert "[OK] market_demo: check found" in captured.out


def test_init_generates_market_compatible_ruff_gate(tmp_path: Path) -> None:
    exit_code = neko_plugin_cli.main(
        [
            "init",
            "ruff_demo",
            "--output",
            str(tmp_path / "n.e.k.o_plugin_ruff_demo"),
        ]
    )

    assert exit_code == 0
    repo_dir = tmp_path / "n.e.k.o_plugin_ruff_demo"
    ruff_config = (repo_dir / "ruff.toml").read_text(encoding="utf-8")
    verify_workflow = (
        repo_dir / ".github" / "workflows" / "verify.yml"
    ).read_text(encoding="utf-8")
    release_workflow = (
        repo_dir / ".github" / "workflows" / "release.yml"
    ).read_text(encoding="utf-8")
    readme = (repo_dir / "README.md").read_text(encoding="utf-8")

    assert ruff_config == '''# Generated by neko-plugin
# managed-template: plugin-market-actions-v1
target-version = "py311"
line-length = 120
extend-exclude = ["vendor"]
respect-gitignore = false
# Sort imports as Market CI does: the plugin's own modules are third-party there.
src = []

[lint]
select = ["E4", "E7", "E9", "F", "I"]

[lint.isort]
detect-same-package = false
'''

    assert "plugin-market-verify.yml@main" in verify_workflow
    assert "plugin-market-release.yml@main" in release_workflow
    assert "uvx ruff" not in verify_workflow
    assert "uvx ruff" not in release_workflow
    assert '''From this plugin repository root:

```bash
uvx ruff==0.12.4 check --ignore-noqa --config ruff.toml .
```''' in readme


def test_generated_ruff_config_ignores_vendor_but_checks_plugin_source(
    tmp_path: Path,
) -> None:
    assert (
        neko_plugin_cli.main(
            [
                "init",
                "ruff_scope_demo",
                "--output",
                str(tmp_path / "n.e.k.o_plugin_ruff_scope_demo"),
            ]
        )
        == 0
    )

    repo_dir = tmp_path / "n.e.k.o_plugin_ruff_scope_demo"
    vendor_file = repo_dir / "vendor" / "dependency.py"
    vendor_file.parent.mkdir()
    vendor_file.write_text("import os\n", encoding="utf-8")
    ruff_command = [
        "uvx",
        "ruff==0.12.4",
        "check",
        "--ignore-noqa",
        "--config",
        "ruff.toml",
        ".",
    ]

    vendor_result = subprocess.run(
        ruff_command,
        cwd=repo_dir,
        capture_output=True,
        check=False,
        text=True,
    )
    assert vendor_result.returncode == 0, vendor_result.stdout + vendor_result.stderr

    (repo_dir / "bad_plugin.py").write_text("import os\n", encoding="utf-8")
    plugin_result = subprocess.run(
        ruff_command,
        cwd=repo_dir,
        capture_output=True,
        check=False,
        text=True,
    )
    assert plugin_result.returncode == 1
    assert "bad_plugin.py" in plugin_result.stdout
    assert "F401" in plugin_result.stdout


# Market CI sorts every non-stdlib import here as third-party: the plugin's own
# top-level module, its own package and ``plugin.sdk`` alike.
_CI_SORTED_IMPORTS = """import json

import helpers_mod
import requests
from plugin.sdk import plugin as sdk_plugin
from ruff_src_demo import helpers_mod as own

print(json, helpers_mod, requests, sdk_plugin, own)
"""
# Sorted as ruff sorts it from the plugin repository root without the Market CI
# settings: ``helpers_mod`` (in ``src``) and ``ruff_src_demo`` (the file's own
# package) are first-party.
_PLUGIN_DIR_SORTED_IMPORTS = """import json

import requests
from plugin.sdk import plugin as sdk_plugin

import helpers_mod
from ruff_src_demo import helpers_mod as own

print(json, helpers_mod, requests, sdk_plugin, own)
"""


@pytest.mark.usefixtures("pinned_ruff")
@pytest.mark.parametrize(
    ("source", "ci_passes"),
    [
        pytest.param(_CI_SORTED_IMPORTS, True, id="ci-sorted"),
        pytest.param(_PLUGIN_DIR_SORTED_IMPORTS, False, id="plugin-dir-sorted"),
    ],
)
def test_generated_ruff_config_sorts_imports_as_market_ci(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, ci_passes: bool
) -> None:
    monkeypatch.delenv("NEKO_PLUGIN_UV", raising=False)
    # Named after the plugin so ``from ruff_src_demo import ...`` is its own package.
    repo_dir = tmp_path / "ruff_src_demo"
    assert neko_plugin_cli.main(["init", "ruff_src_demo", "--output", str(repo_dir)]) == 0
    assert (repo_dir / "__init__.py").is_file()
    (repo_dir / "helpers_mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo_dir / "probe.py").write_text(source, encoding="utf-8")

    # Market CI's workspace: the N.E.K.O checkout and the plugin repository side by side.
    workspace = tmp_path / "workspace"
    (workspace / "neko" / "plugin").mkdir(parents=True)
    shutil.copytree(repo_dir, workspace / "plugin-repo")
    # ruff_command's defaults are the Market CI command (pinned by the precheck tests).
    ci = subprocess.run(
        ruff_command("plugin-repo/"), cwd=workspace, capture_output=True, text=True, check=False
    )
    assert ci.returncode == (0 if ci_passes else 1), ci.stdout + ci.stderr

    # The command the generated README gives, run from the plugin repository root.
    local = subprocess.run(
        ["uvx", f"ruff=={RUFF_LINT_SPEC.version}", "check", "--ignore-noqa", "--config", "ruff.toml", "."],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    assert local.returncode == ci.returncode, local.stdout + local.stderr


def test_init_adapter_scaffold_uses_ruff_clean_imports(tmp_path: Path) -> None:
    assert (
        neko_plugin_cli.main(
            [
                "init",
                "adapter_demo",
                "--type",
                "adapter",
                "--output",
                str(tmp_path / "n.e.k.o_plugin_adapter_demo"),
            ]
        )
        == 0
    )

    plugin_source = (
        tmp_path / "n.e.k.o_plugin_adapter_demo" / "__init__.py"
    ).read_text(encoding="utf-8")
    assert plugin_source.startswith(
        '''from typing import Any

from plugin.sdk.adapter import NekoAdapterPlugin
from plugin.sdk.plugin import Ok, lifecycle, neko_plugin, plugin_entry
'''
    )


def test_init_adapter_can_build_market_release_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_dir = tmp_path / "n.e.k.o_plugin_adapter_demo"
    assert (
        neko_plugin_cli.main(
            [
                "init",
                "adapter_demo",
                "--type",
                "adapter",
                "--output",
                str(plugin_dir),
            ]
        )
        == 0
    )
    _commit_all(plugin_dir)
    monkeypatch.setenv(
        "GITHUB_REPOSITORY",
        "alice/n.e.k.o_plugin_adapter_demo",
    )
    monkeypatch.setenv("GITHUB_REF_NAME", "v0.1.0")
    target_dir = tmp_path / "target"

    exit_code = neko_plugin_cli.main(
        [
            "check",
            "--release",
            "--market-release",
            "--skip-tests",
            "--target-dir",
            str(target_dir),
            str(plugin_dir),
        ]
    )

    assert exit_code == 0
    with zipfile.ZipFile(target_dir / "adapter_demo.neko-plugin") as archive:
        plugin_toml = archive.read(
            "payload/plugins/adapter_demo/plugin.toml"
        ).decode("utf-8")
    assert 'type = "adapter"' in plugin_toml


def test_setup_repo_github_actions_preserves_files_unless_overwrite(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "setup_demo")
    setup_args = [
        "setup-repo",
        str(plugin_dir),
        "--github-actions",
        "--no-readme",
        "--no-tests",
        "--no-gitignore",
        "--no-vscode",
    ]

    assert neko_plugin_cli.main(setup_args) == 0
    ruff_config = plugin_dir / "ruff.toml"
    verify_workflow = plugin_dir / ".github" / "workflows" / "verify.yml"
    release_workflow = plugin_dir / ".github" / "workflows" / "release.yml"
    assert ruff_config.is_file()
    assert verify_workflow.is_file()
    assert release_workflow.is_file()

    ruff_config.write_text("# custom Ruff policy\n", encoding="utf-8")
    verify_workflow.write_text("# custom verify workflow\n", encoding="utf-8")
    assert neko_plugin_cli.main(setup_args) == 0
    assert ruff_config.read_text(encoding="utf-8") == "# custom Ruff policy\n"
    assert verify_workflow.read_text(encoding="utf-8") == "# custom verify workflow\n"

    assert neko_plugin_cli.main([*setup_args, "--overwrite"]) == 0
    assert "target-version" in ruff_config.read_text(encoding="utf-8")
    assert "plugin-market-verify.yml" in verify_workflow.read_text(encoding="utf-8")


def test_setup_repo_generates_support_templates_for_explicit_plugin_path(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "setup_layout")

    assert neko_plugin_cli.main(["setup-repo", str(plugin_dir)]) == 0

    readme = (plugin_dir / "README.md").read_text(encoding="utf-8")
    settings = (plugin_dir / ".vscode" / "settings.json").read_text(
        encoding="utf-8"
    )
    tasks = (plugin_dir / ".vscode" / "tasks.json").read_text(encoding="utf-8")
    assert "From this plugin repository root" in readme
    assert "uv run --project" in readme
    assert "neko-plugin check ." in readme
    assert "neko-plugin publish ." in readme
    assert '"nekoPlugin.repoRoot":' in settings
    assert '"cwd": "${config:nekoPlugin.repoRoot}"' in tasks
    assert "${workspaceFolder}" in tasks


def test_setup_repo_adds_agent_kit_and_preserves_existing_files_unless_overwrite(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "setup_agents")
    setup_args = [
        "setup-repo",
        str(plugin_dir),
        "--no-readme",
        "--no-tests",
        "--no-gitignore",
        "--no-vscode",
    ]

    assert neko_plugin_cli.main(setup_args) == 0
    agents_md = plugin_dir / "AGENTS.md"
    skill_dir = plugin_dir / agent_kit.SKILL_TARGET_DIR
    skill_entry = skill_dir / "SKILL.md"
    reference = skill_dir / "references" / "runtime-model.md"
    snapshot = agent_kit.skill_files()
    # Same renderer as init, so the explicit-path commands are included.
    assert "neko-plugin lint ." in agents_md.read_text(encoding="utf-8")
    assert "neko-plugin precheck ." in agents_md.read_text(encoding="utf-8")
    assert (plugin_dir / "CLAUDE.md").read_text(encoding="utf-8") == agent_kit.render_claude_md()
    assert all(
        (plugin_dir / relative).read_text(encoding="utf-8") == content
        for relative, content in snapshot.items()
    )

    agents_md.write_text("# custom guide\n", encoding="utf-8")
    skill_entry.write_text("# custom skill\n", encoding="utf-8")
    reference.unlink()
    assert neko_plugin_cli.main(setup_args) == 0
    assert agents_md.read_text(encoding="utf-8") == "# custom guide\n"
    assert skill_entry.read_text(encoding="utf-8") == "# custom skill\n"
    assert reference.read_text(encoding="utf-8") == snapshot[
        agent_kit.SKILL_TARGET_DIR / "references" / "runtime-model.md"
    ]

    assert neko_plugin_cli.main([*setup_args, "--overwrite"]) == 0
    assert "neko-plugin lint ." in agents_md.read_text(encoding="utf-8")
    assert skill_entry.read_text(encoding="utf-8") == snapshot[
        agent_kit.SKILL_TARGET_DIR / "SKILL.md"
    ]


@pytest.mark.parametrize(
    ("stamp", "warned"),
    [
        (None, False),  # no snapshot at all: nothing to refresh
        ("", True),  # snapshot without a stamp (generated before stamping)
        ("0.0.1", True),
        ("current", False),
        ("99.0.0", False),
    ],
)
def test_check_warns_about_a_stale_agent_kit_without_changing_the_exit_code(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    stamp: str | None,
    warned: bool,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path, "kit_demo")
    if stamp is not None:
        skill_entry = plugin_dir / agent_kit.SKILL_TARGET_DIR / "SKILL.md"
        skill_entry.parent.mkdir(parents=True)
        version = agent_kit.CLI_VERSION if stamp == "current" else stamp
        header = f'---\nname: neko-plugin\nmetadata:\n  neko-plugin-cli-version: "{version}"\n---\n' if version else ""
        skill_entry.write_text(f"{header}# skill\n", encoding="utf-8")

    exit_code = neko_plugin_cli.main(["check", str(plugin_dir)])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert ("agent kit snapshot is older than this neko-plugin CLI" in out) is warned
    # Some Windows temp paths (e.g. a user name with "!") get the placeholder.
    target = release_cmd._shell_quote(str(plugin_dir)) or release_cmd._PLUGIN_DIR_PLACEHOLDER
    refresh = f"setup-repo {target} --overwrite --no-readme --no-tests --no-gitignore --no-vscode"
    assert (refresh in out) is warned


def test_refresh_hint_never_prints_a_windows_path_cmd_would_expand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(release_cmd, "_WINDOWS_SHELL", True)

    assert release_cmd._shell_quote(r"C:\work\demo dir") == r'"C:\work\demo dir"'
    assert release_cmd._shell_quote(r"C:\work\%K%\demo") is None
    # PowerShell expands these inside double quotes.
    assert release_cmd._shell_quote(r"C:\work\$tmp\demo") is None
    assert release_cmd._shell_quote("C:\\work\\a`b\\demo") is None
    # cmd with delayed expansion expands !NAME! inside double quotes.
    assert release_cmd._shell_quote(r"C:\work\plugin!KIT!") is None
    # PowerShell ends a double-quoted argument at typographic double quotes.
    for quote in ("\u201c", "\u201d", "\u201e"):
        assert release_cmd._shell_quote(f"C:\\work\\a{quote}b\\demo") is None
    fix = release_cmd._suggest_fix(
        "agent kit snapshot is older than this neko-plugin CLI: ...",
        plugin_id="demo",
        plugin_dir=PureWindowsPath(r"C:\work\%K%\demo"),
    )
    assert 'setup-repo "<plugin directory>" --overwrite' in fix
    assert "%K%" not in fix


def test_setup_repo_points_kept_agent_kit_files_at_their_official_sources(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "kept_kit")
    setup_args = ["setup-repo", str(plugin_dir), "--no-readme", "--no-tests", "--no-gitignore", "--no-vscode"]

    assert neko_plugin_cli.main(setup_args) == 0
    assert "[SKIPPED]" not in capsys.readouterr().out

    (plugin_dir / "AGENTS.md").write_text("# my guide\n", encoding="utf-8")
    reference = plugin_dir / agent_kit.SKILL_TARGET_DIR / "references" / "runtime-model.md"
    reference.unlink()
    assert neko_plugin_cli.main(setup_args) == 0
    out = capsys.readouterr().out
    prefix = agent_kit.SOURCE_URL_PREFIX
    assert (
        f"[SKIPPED] AGENTS.md -> {prefix}plugin/neko_plugin_cli/templates/agent_guides/AGENTS.md.tmpl" in out
    )
    assert (
        f"[SKIPPED] .agents/skills/neko-plugin/SKILL.md -> {prefix}.agent/skills/neko-plugin/SKILL.md" in out
    )
    # The missing reference was written, so it is not reported as kept.
    assert "references/runtime-model.md ->" not in out
    assert out.count("[SKIPPED]") == len(agent_kit.skill_files()) + 1  # + CLAUDE.md
    assert "--overwrite" in out
    assert (plugin_dir / "AGENTS.md").read_text(encoding="utf-8") == "# my guide\n"

    assert neko_plugin_cli.main([*setup_args, "--overwrite"]) == 0
    assert "[SKIPPED]" not in capsys.readouterr().out


def test_agent_kit_source_urls_name_files_in_this_repository() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    targets = [Path("AGENTS.md"), Path("CLAUDE.md"), *agent_kit.skill_files()]

    for target in targets:
        url = agent_kit.source_url(target)
        assert url is not None and url.startswith(agent_kit.SOURCE_URL_PREFIX), target
        assert (repo_root / url.removeprefix(agent_kit.SOURCE_URL_PREFIX)).is_file(), url
    assert agent_kit.source_url(Path("README.md")) is None


def test_setup_repo_overwrite_leaves_symlinked_guides_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "linked_kit")
    setup_args = ["setup-repo", str(plugin_dir), "--no-readme", "--no-tests", "--no-gitignore", "--no-vscode"]
    assert neko_plugin_cli.main(setup_args) == 0
    claude_md = plugin_dir / "CLAUDE.md"
    claude_md.unlink()
    try:
        claude_md.symlink_to("AGENTS.md")
    except OSError:
        pytest.skip("symlinks are not available here")
    agents_md = (plugin_dir / "AGENTS.md").read_text(encoding="utf-8")

    assert neko_plugin_cli.main([*setup_args, "--overwrite"]) == 0

    assert "CLAUDE.md ->" not in capsys.readouterr().out
    assert claude_md.is_symlink()
    assert (plugin_dir / "AGENTS.md").read_text(encoding="utf-8") == agents_md


def test_setup_repo_overwrite_never_writes_through_a_linked_skill_folder(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "shared_kit")
    shared = tmp_path / "shared-skills"
    (shared / "neko-plugin").mkdir(parents=True)
    (shared / "neko-plugin" / "SKILL.md").write_text("# shared skill\n", encoding="utf-8")
    (plugin_dir / ".agents").mkdir()
    try:
        (plugin_dir / ".agents" / "skills").symlink_to(shared, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available here")
    setup_args = ["setup-repo", str(plugin_dir), "--no-readme", "--no-tests", "--no-gitignore", "--no-vscode"]

    assert neko_plugin_cli.main([*setup_args, "--overwrite"]) == 0

    assert (shared / "neko-plugin" / "SKILL.md").read_text(encoding="utf-8") == "# shared skill\n"
    assert sorted(path.name for path in (shared / "neko-plugin").iterdir()) == ["SKILL.md"]
    assert (plugin_dir / "AGENTS.md").is_file()
    assert ".agents/skills" not in capsys.readouterr().out


def test_check_leaves_a_linked_skill_snapshot_to_its_owner(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path, "linked_snapshot")
    shared = tmp_path / "shared-skills"
    (shared / "neko-plugin").mkdir(parents=True)
    (shared / "neko-plugin" / "SKILL.md").write_text("# unstamped shared skill\n", encoding="utf-8")
    (plugin_dir / ".agents").mkdir()
    try:
        (plugin_dir / ".agents" / "skills").symlink_to(shared, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available here")

    # check already rejects the link itself; a refresh hint on top could never
    # clear, because setup-repo --overwrite skips linked targets.
    neko_plugin_cli.main(["check", str(plugin_dir)])
    captured = capsys.readouterr()
    assert "must not contain symbolic links" in captured.err
    assert "agent kit snapshot" not in captured.out


def test_agent_kit_guards_treat_a_windows_junction_as_a_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "junction_kit")
    # A junction is a real directory to is_symlink() on Python 3.11; only
    # readlink reveals it, so fake readlink for this one directory.
    junction = plugin_dir / ".agents" / "skills"
    (junction / "neko-plugin").mkdir(parents=True)
    shared_skill = junction / "neko-plugin" / "SKILL.md"
    shared_skill.write_text("# unstamped shared skill\n", encoding="utf-8")
    real_readlink = os.readlink

    def readlink(path, *args, **kwargs):
        if Path(path) == junction:
            return str(tmp_path / "shared-skills")
        return real_readlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", readlink)

    # check rejects the junction itself, as it does a symlink; a refresh hint
    # on top could never clear.
    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 1
    captured = capsys.readouterr()
    assert "must not contain symbolic links: .agents" in captured.err
    assert "agent kit snapshot" not in captured.out

    setup_args = ["setup-repo", str(plugin_dir), "--no-readme", "--no-tests", "--no-gitignore", "--no-vscode"]
    assert neko_plugin_cli.main([*setup_args, "--overwrite"]) == 0
    assert shared_skill.read_text(encoding="utf-8") == "# unstamped shared skill\n"
    assert sorted(path.name for path in (junction / "neko-plugin").iterdir()) == ["SKILL.md"]
    assert (plugin_dir / "AGENTS.md").is_file()


def test_check_ignores_an_agent_kit_snapshot_it_cannot_read(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path, "unreadable_kit")
    skill_entry = plugin_dir / agent_kit.SKILL_TARGET_DIR / "SKILL.md"
    skill_entry.parent.mkdir(parents=True)
    skill_entry.write_bytes(b"\xff\xfe not utf-8 \x80")

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    assert "agent kit snapshot" not in capsys.readouterr().out


def test_check_ignores_an_agent_kit_it_cannot_inspect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path, "locked_kit")
    real_is_file = Path.is_file

    def denied(path: Path) -> bool:
        if path.name == "SKILL.md":
            raise PermissionError(13, "Permission denied", str(path))
        return real_is_file(path)

    monkeypatch.setattr(Path, "is_file", denied)

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    assert "agent kit snapshot" not in capsys.readouterr().out


@pytest.mark.parametrize("parent", ["repo", "my $HOME (copy)"])
def test_suggested_refresh_only_rewrites_the_agent_kit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    parent: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / parent, "refresh_kit")
    assert neko_plugin_cli.main(["setup-repo", str(plugin_dir)]) == 0
    skill_entry = plugin_dir / agent_kit.SKILL_TARGET_DIR / "SKILL.md"
    skill_entry.write_text("# old snapshot\n", encoding="utf-8")
    readme = plugin_dir / "README.md"
    readme.write_text("# my readme\n", encoding="utf-8")
    capsys.readouterr()

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    fix = next(line for line in capsys.readouterr().out.splitlines() if "setup-repo" in line and "--overwrite" in line)
    # Parse the command the way the user's shell would; the path may hold
    # spaces, "$" and parentheses.
    refresh = fix.split("fix: neko-plugin ", 1)[1].split(" --no-vscode", 1)[0] + " --no-vscode"
    if os.name == "nt":
        arguments = [arg.strip('"') for arg in shlex.split(refresh, posix=False)]
        if any(char in str(plugin_dir) for char in release_cmd._WINDOWS_EXPANDING_CHARS):
            # No Windows quoting keeps such a path literal in both cmd and
            # PowerShell, so the hint names a placeholder for the user to fill.
            assert arguments[1] == "<plugin directory>"
            arguments[1] = str(plugin_dir)
    else:
        arguments = shlex.split(refresh)
        # A real shell must not expand anything in the quoted path.
        target = refresh.removeprefix("setup-repo ").split(" --overwrite", 1)[0]
        echoed = subprocess.run(["sh", "-c", f"printf %s {target}"], capture_output=True, text=True, check=True)
        assert echoed.stdout == str(plugin_dir)
    assert arguments[1] == str(plugin_dir)
    assert neko_plugin_cli.main(arguments) == 0

    assert readme.read_text(encoding="utf-8") == "# my readme\n"
    assert agent_kit.snapshot_cli_version(skill_entry.read_text(encoding="utf-8")) == agent_kit.CLI_VERSION
    capsys.readouterr()
    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    assert "agent kit snapshot" not in capsys.readouterr().out


@pytest.mark.parametrize("parent", ["my plugins", "my $HOME (copy)"])
def test_suggested_setup_repo_fix_works_outside_the_plugins_root(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    parent: str,
) -> None:
    # setup-repo resolves a bare id only under the plugins root, so the hint
    # must name the plugin directory for a plugin kept anywhere else.
    plugin_dir = _make_plugin_dir(tmp_path / parent, "outside_root")

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    out = capsys.readouterr().out
    assert "README.md is missing" in out
    fix = next(line for line in out.splitlines() if "setup-repo" in line and "--github-actions" in line)
    command = fix.split("fix: neko-plugin ", 1)[1]
    if os.name == "nt":
        arguments = [arg.strip('"') for arg in shlex.split(command, posix=False)]
        if any(char in str(plugin_dir) for char in release_cmd._WINDOWS_EXPANDING_CHARS):
            assert arguments[1] == "<plugin directory>"
            arguments[1] = str(plugin_dir)
    else:
        arguments = shlex.split(command)
    assert arguments == ["setup-repo", str(plugin_dir), "--github-actions"]
    assert neko_plugin_cli.main(arguments) == 0

    capsys.readouterr()
    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    assert "--github-actions" not in capsys.readouterr().out


def test_fix_lines_name_the_directory_behind_a_placeholder_on_their_own_line(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(release_cmd, "_WINDOWS_SHELL", True)
    plugin_dir = Path(r"C:\work\%K%\demo")
    issues = [
        ("warning", "README.md is missing"),
        ("warning", "plugin source directory does not have its own git repository"),
        ("warning", "git remote 'origin' is not configured"),
    ]
    release_cmd._print_issues(issues, plugin_id="demo", plugin_dir=plugin_dir, show_fixes=True)
    lines = capsys.readouterr().out.splitlines()
    note = f"    plugin directory: {plugin_dir}"
    # The fix lines themselves never carry a path cmd would expand.
    assert lines[1] == '    fix: neko-plugin setup-repo "<plugin directory>" --github-actions'
    assert lines[2] == note
    assert lines[4] == '    fix: git -C "<plugin directory>" init'
    assert lines[5] == note
    # No placeholder, no note.
    assert lines[7:] == ["    fix: git remote add origin \"<repository-url>\""]

    monkeypatch.setattr(release_cmd, "_WINDOWS_SHELL", False)
    release_cmd._print_issues(issues[:1], plugin_id="demo", plugin_dir=Path("/work/demo"), show_fixes=True)
    assert "plugin directory:" not in capsys.readouterr().out


def test_suggested_setup_repo_fix_falls_back_to_the_id_without_a_directory() -> None:
    assert (
        release_cmd._suggest_fix("README.md is missing", plugin_id="demo", plugin_dir=None)
        == "neko-plugin setup-repo demo --github-actions"
    )


@pytest.mark.parametrize("parent", ["my plugins", "my $HOME (copy)"])
def test_suggested_git_init_fix_quotes_the_plugin_directory(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    parent: str,
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    # Keep git from finding a repository that happens to enclose tmp_path.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plugin_dir = _make_plugin_dir(tmp_path / parent, "no_repo")

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    out = capsys.readouterr().out
    assert "does not have its own git repository" in out
    fix = next(line for line in out.splitlines() if line.strip().startswith("fix: git ") and " init" in line)
    command = fix.split("fix: ", 1)[1]
    if os.name == "nt":
        arguments = [arg.strip('"') for arg in shlex.split(command, posix=False)]
        if any(char in str(plugin_dir) for char in release_cmd._WINDOWS_EXPANDING_CHARS):
            assert arguments[2] == "<plugin directory>"
            arguments[2] = str(plugin_dir)
    else:
        arguments = shlex.split(command)
    assert arguments == ["git", "-C", str(plugin_dir), "init"]
    subprocess.run([*arguments[:3], "init", "-q"], check=True)

    capsys.readouterr()
    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    assert "does not have its own git repository" not in capsys.readouterr().out


def test_check_does_not_flag_a_freshly_generated_agent_kit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "fresh_kit")
    assert neko_plugin_cli.main(["setup-repo", str(plugin_dir)]) == 0
    capsys.readouterr()

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    assert "agent kit snapshot" not in capsys.readouterr().out


def test_setup_repo_upgrade_github_actions_adds_only_managed_action_files(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "upgrade_demo")

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 0
    )

    assert (plugin_dir / "ruff.toml").is_file()
    assert (plugin_dir / ".github" / "workflows" / "verify.yml").is_file()
    assert (plugin_dir / ".github" / "workflows" / "release.yml").is_file()
    assert not (plugin_dir / "README.md").exists()
    assert not (plugin_dir / "tests").exists()
    assert not (plugin_dir / ".gitignore").exists()
    assert not (plugin_dir / ".vscode").exists()

    captured = capsys.readouterr()
    assert "[ADD] ruff.toml" in captured.out
    assert "[ADD] .github/workflows/verify.yml" in captured.out
    assert "[ADD] .github/workflows/release.yml" in captured.out


def test_setup_repo_upgrade_github_actions_aborts_atomically_on_conflict(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "conflict_demo")
    verify_workflow = plugin_dir / ".github" / "workflows" / "verify.yml"
    verify_workflow.parent.mkdir(parents=True)
    verify_workflow.write_text("# custom verification\n", encoding="utf-8")

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 1
    )

    assert verify_workflow.read_text(encoding="utf-8") == "# custom verification\n"
    assert not (plugin_dir / "ruff.toml").exists()
    assert not (plugin_dir / ".github" / "workflows" / "release.yml").exists()
    captured = capsys.readouterr()
    assert "[CONFLICT] .github/workflows/verify.yml" in captured.err
    assert "No files were changed." in captured.err


def test_setup_repo_upgrade_github_actions_treats_invalid_parent_as_conflict(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "parent_conflict_demo")
    github_path = plugin_dir / ".github"
    github_path.write_text("not a directory\n", encoding="utf-8")

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 1
    )

    assert github_path.read_text(encoding="utf-8") == "not a directory\n"
    assert not (plugin_dir / "ruff.toml").exists()
    captured = capsys.readouterr()
    assert "[CONFLICT] .github/workflows/verify.yml" in captured.err
    assert "[CONFLICT] .github/workflows/release.yml" in captured.err
    assert "No files were changed." in captured.err


def test_setup_repo_upgrade_github_actions_dry_run_only_prints_plan(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "dry_run_demo")

    assert (
        neko_plugin_cli.main(
            [
                "setup-repo",
                str(plugin_dir),
                "--upgrade-github-actions",
                "--dry-run",
            ]
        )
        == 0
    )

    assert not (plugin_dir / "ruff.toml").exists()
    assert not (plugin_dir / ".github").exists()
    captured = capsys.readouterr()
    assert "[ADD] ruff.toml" in captured.out
    assert "Dry run; no files were changed." in captured.out


def test_setup_repo_upgrade_github_actions_replaces_recognized_legacy_templates(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "legacy_demo")
    ruff_config = plugin_dir / "ruff.toml"
    verify_workflow = plugin_dir / ".github" / "workflows" / "verify.yml"
    release_workflow = plugin_dir / ".github" / "workflows" / "release.yml"
    verify_workflow.parent.mkdir(parents=True)
    ruff_config.write_text(
        'target-version = "py311"\n'
        "line-length = 120\n"
        'extend-exclude = ["vendor"]\n'
        "respect-gitignore = false\n\n"
        "[lint]\n"
        'select = ["E4", "E7", "E9", "F", "I"]\n',
        encoding="utf-8",
    )
    verify_workflow.write_text(
        "name: Verify N.E.K.O Plugin\n\n"
        "on:\n  push:\n  pull_request:\n  workflow_dispatch:\n\n"
        "permissions:\n  contents: read\n\n"
        "jobs:\n  verify:\n"
        "    uses: Project-N-E-K-O/N.E.K.O/.github/workflows/"
        "plugin-market-verify.yml@main\n"
        "    with:\n      plugin-id: legacy_demo\n      neko-ref: main\n",
        encoding="utf-8",
    )
    release_workflow.write_text(
        "name: Release N.E.K.O Plugin\n\n"
        "on:\n  push:\n    tags:\n      - \"v*\"\n  workflow_dispatch:\n\n"
        "permissions:\n  contents: write\n\n"
        "jobs:\n  release:\n"
        "    uses: Project-N-E-K-O/N.E.K.O/.github/workflows/"
        "plugin-market-release.yml@main\n"
        "    with:\n      plugin-id: legacy_demo\n      neko-ref: main\n",
        encoding="utf-8",
    )

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 0
    )

    for path in (ruff_config, verify_workflow, release_workflow):
        assert "managed-template: plugin-market-actions-v1" in path.read_text(
            encoding="utf-8"
        )
    captured = capsys.readouterr()
    assert captured.out.count("[UPGRADE]") == 3


# The managed ruff.toml emitted before the Market CI import-sorting settings.
_PREVIOUS_RUFF_CONFIG = (
    "# Generated by neko-plugin\n"
    "# managed-template: plugin-market-actions-v1\n"
    'target-version = "py311"\n'
    "line-length = 120\n"
    'extend-exclude = ["vendor"]\n'
    "respect-gitignore = false\n\n"
    "[lint]\n"
    'select = ["E4", "E7", "E9", "F", "I"]\n'
)


def test_setup_repo_upgrade_github_actions_keeps_the_previous_managed_ruff_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Repositories generated before the import-sorting settings keep their ruff.toml, and it does not
    # block upgrading the workflows next to it.
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "legacy_demo")
    ruff_config = plugin_dir / "ruff.toml"
    ruff_config.write_text(_PREVIOUS_RUFF_CONFIG, encoding="utf-8")
    assert render_ruff_config() != _PREVIOUS_RUFF_CONFIG

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 0
    )

    out = capsys.readouterr().out
    assert "[CURRENT] ruff.toml" in out
    assert "[ADD] .github/workflows/release.yml" in out
    assert ruff_config.read_text(encoding="utf-8") == _PREVIOUS_RUFF_CONFIG


def test_setup_repo_upgrade_github_actions_adds_attestation_permissions(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "legacy_demo")
    release_workflow = plugin_dir / ".github" / "workflows" / "release.yml"
    release_workflow.parent.mkdir(parents=True)
    # Managed caller emitted before the reusable workflow signed provenance.
    release_workflow.write_text(
        "# Generated by neko-plugin\n"
        "# managed-template: plugin-market-actions-v1\n"
        "name: Release N.E.K.O Plugin\n\n"
        "on:\n  push:\n    tags:\n      - \"v*\"\n  workflow_dispatch:\n\n"
        "permissions:\n  contents: write\n\n"
        "jobs:\n  release:\n"
        "    uses: Project-N-E-K-O/N.E.K.O/.github/workflows/"
        "plugin-market-release.yml@main\n"
        "    with:\n      plugin-id: legacy_demo\n"
        "      neko-repository: Project-N-E-K-O/N.E.K.O\n"
        "      neko-ref: main\n",
        encoding="utf-8",
    )

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 0
    )

    assert "[UPGRADE] .github/workflows/release.yml" in capsys.readouterr().out
    assert release_workflow.read_text(encoding="utf-8") == render_release_workflow(
        PluginSpec(plugin_id="legacy_demo")
    )
    assert "  id-token: write\n  attestations: write\n" in release_workflow.read_text(
        encoding="utf-8"
    )


def test_setup_repo_upgrade_github_actions_adds_verify_attestation_permissions(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "legacy_demo")
    verify_workflow = plugin_dir / ".github" / "workflows" / "verify.yml"
    verify_workflow.parent.mkdir(parents=True)
    # Managed caller emitted before the reusable verify workflow signed provenance.
    verify_workflow.write_text(
        "# Generated by neko-plugin\n"
        "# managed-template: plugin-market-actions-v1\n"
        "name: Verify N.E.K.O Plugin\n\n"
        "on:\n  push:\n  pull_request:\n  workflow_dispatch:\n\n"
        "permissions:\n  contents: read\n\n"
        "jobs:\n  verify:\n"
        "    uses: Project-N-E-K-O/N.E.K.O/.github/workflows/"
        "plugin-market-verify.yml@main\n"
        "    with:\n      plugin-id: legacy_demo\n"
        "      neko-repository: Project-N-E-K-O/N.E.K.O\n"
        "      neko-ref: main\n",
        encoding="utf-8",
    )

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 0
    )

    assert "[UPGRADE] .github/workflows/verify.yml" in capsys.readouterr().out
    assert verify_workflow.read_text(encoding="utf-8") == render_verify_workflow(
        PluginSpec(plugin_id="legacy_demo")
    )
    assert "  id-token: write\n  attestations: write\n" in verify_workflow.read_text(
        encoding="utf-8"
    )


def test_setup_repo_upgrade_github_actions_preserves_optional_workflow_inputs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "neko_tavern")
    verify_workflow = plugin_dir / ".github" / "workflows" / "verify.yml"
    verify_workflow.parent.mkdir(parents=True)
    verify_workflow.write_text(
        "# Generated by neko-plugin\n"
        "# managed-template: plugin-market-actions-v1\n"
        "name: Verify N.E.K.O Plugin\n\n"
        "on:\n  push:\n  pull_request:\n  workflow_dispatch:\n\n"
        "permissions:\n  contents: read\n\n"
        "jobs:\n  verify:\n"
        "    uses: Project-N-E-K-O/N.E.K.O/.github/workflows/"
        "plugin-market-verify.yml@main\n"
        "    with:\n      plugin-id: neko_tavern\n"
        "      plugin-directory: neko_tavern\n"
        "      package-name: custom.neko-plugin\n"
        "      neko-repository: Project-N-E-K-O/N.E.K.O\n"
        "      neko-ref: main\n",
        encoding="utf-8",
    )

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 0
    )

    out = capsys.readouterr().out
    assert "[UPGRADE] .github/workflows/verify.yml" in out
    expected = render_verify_workflow(
        PluginSpec(plugin_id="neko_tavern"),
        plugin_directory="neko_tavern",
        package_name="custom.neko-plugin",
    )
    assert verify_workflow.read_text(encoding="utf-8") == expected
    assert "      plugin-directory: neko_tavern\n" in expected
    assert "      package-name: custom.neko-plugin\n" in expected

    # A follow-up run must recognize the upgraded workflow as CURRENT.
    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 0
    )
    assert "[CURRENT] .github/workflows/verify.yml" in capsys.readouterr().out


def test_setup_repo_upgrade_github_actions_still_flags_custom_jobs_with_plugin_directory(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "neko_tavern")
    release_workflow = plugin_dir / ".github" / "workflows" / "release.yml"
    release_workflow.parent.mkdir(parents=True)
    original = (
        "# Generated by neko-plugin\n"
        "# managed-template: plugin-market-actions-v1\n"
        "name: Release N.E.K.O Plugin\n\n"
        "on:\n  push:\n    tags:\n      - \"v*\"\n  workflow_dispatch:\n\n"
        "permissions:\n  contents: write\n  id-token: write\n  attestations: write\n\n"
        "jobs:\n  release:\n"
        "    uses: Project-N-E-K-O/N.E.K.O/.github/workflows/"
        "plugin-market-release.yml@main\n"
        "    with:\n      plugin-id: neko_tavern\n"
        "      plugin-directory: neko_tavern\n"
        "      neko-repository: Project-N-E-K-O/N.E.K.O\n"
        "      neko-ref: main\n\n"
        "  release-notes:\n    needs: release\n    runs-on: ubuntu-latest\n"
    )
    release_workflow.write_text(original, encoding="utf-8")

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 1
    )
    assert release_workflow.read_text(encoding="utf-8") == original
    assert "[CONFLICT] .github/workflows/release.yml" in capsys.readouterr().err


def test_setup_repo_upgrade_github_actions_rejects_yaml_anchors_in_inputs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "neko_tavern")
    verify_workflow = plugin_dir / ".github" / "workflows" / "verify.yml"
    verify_workflow.parent.mkdir(parents=True)
    original = (
        "# Generated by neko-plugin\n"
        "# managed-template: plugin-market-actions-v1\n"
        "name: Verify N.E.K.O Plugin\n\n"
        "on:\n  push:\n  pull_request:\n  workflow_dispatch:\n\n"
        "permissions:\n  contents: read\n\n"
        "jobs:\n  verify:\n"
        "    uses: Project-N-E-K-O/N.E.K.O/.github/workflows/"
        "plugin-market-verify.yml@main\n"
        "    with:\n      plugin-id: neko_tavern\n"
        "      package-name: &pkg custom.neko-plugin\n"
        "      plugin-directory: *pkg\n"
        "      neko-repository: Project-N-E-K-O/N.E.K.O\n"
        "      neko-ref: main\n"
    )
    verify_workflow.write_text(original, encoding="utf-8")

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 1
    )
    assert verify_workflow.read_text(encoding="utf-8") == original
    assert "[CONFLICT] .github/workflows/verify.yml" in capsys.readouterr().err


@pytest.mark.parametrize("bad_dir", ["- plugins", "-", ",plugins", "]plugins", "}plugins"])
def test_setup_repo_upgrade_github_actions_rejects_yaml_indicator_prefixes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    bad_dir: str,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "neko_tavern")
    verify_workflow = plugin_dir / ".github" / "workflows" / "verify.yml"
    verify_workflow.parent.mkdir(parents=True)
    original = (
        "# Generated by neko-plugin\n"
        "# managed-template: plugin-market-actions-v1\n"
        "name: Verify N.E.K.O Plugin\n\n"
        "on:\n  push:\n  pull_request:\n  workflow_dispatch:\n\n"
        "permissions:\n  contents: read\n\n"
        "jobs:\n  verify:\n"
        "    uses: Project-N-E-K-O/N.E.K.O/.github/workflows/"
        "plugin-market-verify.yml@main\n"
        "    with:\n      plugin-id: neko_tavern\n"
        f"      plugin-directory: {bad_dir}\n"
        "      neko-repository: Project-N-E-K-O/N.E.K.O\n"
        "      neko-ref: main\n"
    )
    verify_workflow.write_text(original, encoding="utf-8")

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 1
    )
    assert verify_workflow.read_text(encoding="utf-8") == original
    assert "[CONFLICT] .github/workflows/verify.yml" in capsys.readouterr().err


def test_setup_repo_upgrade_github_actions_replaces_real_inline_legacy_workflows(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "legacy_demo")
    fixture_dir = (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "neko_plugin_cli"
        / "legacy_market_actions"
        / "v0"
    )
    workflow_dir = plugin_dir / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    for workflow_name in ("verify.yml", "release.yml"):
        (workflow_dir / workflow_name).write_text(
            (fixture_dir / workflow_name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 0
    )

    assert (plugin_dir / "ruff.toml").is_file()
    for workflow_name in ("verify.yml", "release.yml"):
        workflow = (workflow_dir / workflow_name).read_text(encoding="utf-8")
        assert "managed-template: plugin-market-actions-v1" in workflow
        assert "runs-on:" not in workflow
    captured = capsys.readouterr()
    assert captured.out.count("[ADD]") == 1
    assert captured.out.count("[UPGRADE]") == 2


def test_setup_repo_upgrade_github_actions_rejects_modified_legacy_workflow(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "legacy_demo")
    fixture = (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "neko_plugin_cli"
        / "legacy_market_actions"
        / "v0"
        / "verify.yml"
    ).read_text(encoding="utf-8")
    verify_workflow = plugin_dir / ".github" / "workflows" / "verify.yml"
    verify_workflow.parent.mkdir(parents=True)
    modified = fixture.replace(
        "name: Verify N.E.K.O Plugin",
        "name: Custom Plugin Verification",
        1,
    )
    verify_workflow.write_text(modified, encoding="utf-8")

    assert (
        neko_plugin_cli.main(
            ["setup-repo", str(plugin_dir), "--upgrade-github-actions"]
        )
        == 1
    )

    assert verify_workflow.read_text(encoding="utf-8") == modified
    assert not (plugin_dir / "ruff.toml").exists()
    assert not (plugin_dir / ".github" / "workflows" / "release.yml").exists()
    captured = capsys.readouterr()
    assert "[CONFLICT] .github/workflows/verify.yml" in captured.err
    assert "No files were changed." in captured.err


def test_setup_repo_upgrade_github_actions_rejects_overwrite(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo", "overwrite_demo")

    assert (
        neko_plugin_cli.main(
            [
                "setup-repo",
                str(plugin_dir),
                "--upgrade-github-actions",
                "--overwrite",
            ]
        )
        == 1
    )

    assert not (plugin_dir / "ruff.toml").exists()
    captured = capsys.readouterr()
    assert "--upgrade-github-actions cannot be used with --overwrite" in captured.err


def test_advanced_scaffold_with_github_actions_uses_ruff_clean_imports(
    tmp_path: Path,
) -> None:
    target_dir = tmp_path / "advanced_demo"
    generate_plugin(
        PluginSpec(
            plugin_id="advanced_demo",
            features=[
                "lifecycle",
                "entry_point",
                "timer",
            ],
            create_github_actions=True,
        ),
        target_dir,
        repo_root=tmp_path,
    )

    plugin_source = (target_dir / "__init__.py").read_text(encoding="utf-8")
    assert plugin_source.startswith(
        '''from typing import Any

from plugin.sdk.plugin import (
    NekoPluginBase,
    Ok,
    lifecycle,
    neko_plugin,
    plugin_entry,
    timer_interval,
)
'''
    )


def test_advanced_scaffold_always_generates_async_lifecycle_and_timer_handlers(
    tmp_path: Path,
) -> None:
    target_dir = tmp_path / "async_default_demo"
    generate_plugin(
        PluginSpec(
            plugin_id="async_default_demo",
            features=[
                "lifecycle",
                "entry_point",
                "timer",
            ],
            create_github_actions=True,
        ),
        target_dir,
        repo_root=tmp_path,
    )

    plugin_source = (target_dir / "__init__.py").read_text(encoding="utf-8")
    assert "    async def on_startup(self, **_):" in plugin_source
    assert "    async def on_shutdown(self, **_):" in plugin_source
    assert "    async def heartbeat(self, **_):" in plugin_source
    assert "\n    def on_startup(" not in plugin_source
    assert "\n    def on_shutdown(" not in plugin_source
    assert "\n    def heartbeat(" not in plugin_source

    issues = validate_plugin_dir(target_dir, strict=True)
    assert not [msg for level, msg in issues if level == "error"], issues


def test_init_documents_and_exposes_dependency_sync(tmp_path: Path) -> None:
    exit_code = neko_plugin_cli.main(
        [
            "init",
            "dependency_demo",
            "--output",
            str(tmp_path / "n.e.k.o_plugin_dependency_demo"),
        ]
    )

    assert exit_code == 0
    repo_dir = tmp_path / "n.e.k.o_plugin_dependency_demo"
    readme = (repo_dir / "README.md").read_text(encoding="utf-8")
    tasks = (repo_dir / ".vscode" / "tasks.json").read_text(encoding="utf-8")

    sync_command = "uv run --project"
    assert sync_command in readme
    assert "neko-plugin sync . --clean" in readme
    assert "`vendor/`" in readme
    assert "not committed" in readme
    assert "neko-plugin publish ." in readme
    assert "neko-plugin publish github ." in readme
    assert (
        "neko-plugin publish market "
        "https://github.com/owner/repo/releases/tag/v0.1.0"
    ) in readme
    assert "Use that GitHub Release URL when publishing" not in readme
    assert "N.E.K.O: sync dependency_demo" in tasks
    assert (
        'uv run neko-plugin sync \\"${workspaceFolder}\\" --clean'
        in tasks
    )


def test_sync_without_pyproject_is_successful_noop(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path, "no_pyproject")
    vendor_file = plugin_dir / "vendor" / "legacy_dependency.py"
    vendor_file.parent.mkdir()
    vendor_file.write_text("value = 1\n", encoding="utf-8")

    exit_code = neko_plugin_cli.main(["sync", str(plugin_dir), "--clean"])

    assert exit_code == 0
    assert vendor_file.is_file()
    captured = capsys.readouterr()
    assert "[OK] no_pyproject: no external dependencies to sync" in captured.out


def test_market_release_check_enforces_repo_and_tag_conventions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        neko_plugin_cli.main(
            [
                "init",
                "market_demo",
                "--output",
                str(tmp_path / "n.e.k.o_plugin_market_demo"),
            ]
        )
        == 0
    )
    _commit_all(tmp_path / "n.e.k.o_plugin_market_demo")

    monkeypatch.setenv("GITHUB_REPOSITORY", "alice/n.e.k.o_plugin_market_demo")
    monkeypatch.setenv("GITHUB_REF_NAME", "v0.1.0")
    assert (
        neko_plugin_cli.main(
            [
                "check",
                str(tmp_path / "n.e.k.o_plugin_market_demo"),
                "--release",
                "--market-release",
                "--skip-tests",
                "--target-dir",
                str(tmp_path / "target"),
            ]
        )
        == 0
    )

    monkeypatch.setenv("GITHUB_REF_NAME", "v9.9.9")
    assert (
        neko_plugin_cli.main(
            [
                "check",
                str(tmp_path / "n.e.k.o_plugin_market_demo"),
                "--release",
                "--market-release",
                "--skip-tests",
                "--target-dir",
                str(tmp_path / "target-bad"),
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert "release tag v9.9.9 does not match plugin.toml version 0.1.0" in captured.err


def test_market_release_check_rejects_legacy_non_market_plugin_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = tmp_path / "n.e.k.o_plugin_market_demo"
    assert (
        neko_plugin_cli.main(
            ["init", "market_demo", "--output", str(plugin_dir)]
        )
        == 0
    )
    plugin_toml = plugin_dir / "plugin.toml"
    plugin_toml.write_text(
        plugin_toml.read_text(encoding="utf-8").replace(
            'id = "market_demo"',
            'id = "Demo"',
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_REPOSITORY", "alice/n.e.k.o_plugin_Demo")
    monkeypatch.setenv("GITHUB_REF_NAME", "v0.1.0")

    exit_code = neko_plugin_cli.main(
        [
            "check",
            str(plugin_dir),
            "--release",
            "--market-release",
            "--skip-tests",
            "--target-dir",
            str(tmp_path / "target"),
        ]
    )

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "Market plugin ID must match ^[a-z][a-z0-9_]*$" in error


def test_setup_repo_git_skips_when_plugin_has_its_own_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo")
    (plugin_dir / ".git").mkdir()
    calls: list[list[str]] = []

    def fake_run_git(command: list[str], *, cwd: Path) -> None:
        calls.append(command)

    monkeypatch.setattr(init_cmd, "_run_git", fake_run_git)

    assert init_cmd._initialize_git_repo(plugin_dir) is False

    assert calls == []


def test_setup_repo_git_initializes_plugin_inside_a_parent_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A parent checkout (such as N.E.K.O itself) is not the plugin's repository.
    plugin_dir = _make_plugin_dir(tmp_path / "repo")
    (tmp_path / "repo" / ".git").mkdir()
    calls: list[tuple[list[str], Path]] = []

    def fake_run_git(command: list[str], *, cwd: Path) -> None:
        calls.append((command, cwd))

    monkeypatch.setattr(init_cmd, "_run_git", fake_run_git)

    assert init_cmd._initialize_git_repo(plugin_dir) is True

    assert calls == [
        (["init"], plugin_dir),
        (["symbolic-ref", "HEAD", "refs/heads/main"], plugin_dir),
    ]


def test_git_remote_requires_new_repository(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo")
    (plugin_dir / ".git").mkdir()

    with pytest.raises(RuntimeError, match="--remote") as exc_info:
        init_cmd._initialize_git_repo(plugin_dir, remote="https://example.invalid/demo.git")

    assert "remote add origin https://example.invalid/demo.git" in str(exc_info.value)


def test_git_preflight_remote_fails_before_writing_files(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo")
    (plugin_dir / ".git").mkdir()
    before = sorted(path.name for path in plugin_dir.iterdir())

    with pytest.raises(RuntimeError, match="--remote"):
        init_cmd._preflight_git_request(
            plugin_dir,
            initialize_git=True,
            remote="https://example.invalid/demo.git",
        )

    assert sorted(path.name for path in plugin_dir.iterdir()) == before


def test_git_preflight_skips_git_binary_check_when_plugin_has_its_own_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path / "repo")
    (plugin_dir / ".git").mkdir()
    monkeypatch.setattr(init_cmd.shutil, "which", lambda _: None)

    init_cmd._preflight_git_request(plugin_dir, initialize_git=True)


def test_validate_walk_raises_on_an_unreadable_subtree(tmp_path: Path, monkeypatch) -> None:
    # A check must not pass while skipping files it could not list.
    import os

    from plugin.neko_plugin_cli.commands import validate_cmd

    plugin_dir = _make_plugin_dir(tmp_path)
    (plugin_dir / "broken").mkdir()
    real_scandir = os.scandir

    def scandir(path="."):
        if Path(path) == plugin_dir / "broken":
            raise OSError(5, "I/O error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(OSError):
        validate_cmd._plugin_python_files(plugin_dir)



def _init_committed(tmp_path: Path, plugin_id: str = "gate_demo") -> Path:
    plugin_dir = tmp_path / f"n.e.k.o_plugin_{plugin_id}"
    assert neko_plugin_cli.main(["init", plugin_id, "--output", str(plugin_dir)]) == 0
    _commit_all(plugin_dir)
    return plugin_dir


def _release_check(plugin_dir: Path, target: Path, *extra: str) -> int:
    return neko_plugin_cli.main(
        ["check", str(plugin_dir), "--release", "--skip-tests", "--target-dir", str(target), *extra]
    )


def test_release_check_rejects_files_ci_would_not_check_out(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _init_committed(tmp_path)
    assert _release_check(plugin_dir, tmp_path / "target-clean") == 0
    capsys.readouterr()

    subprocess.run(["git", "rm", "-q", "--cached", "README.md"], cwd=plugin_dir, check=True)

    assert _release_check(plugin_dir, tmp_path / "target") == 1
    err = capsys.readouterr().err
    assert "[ERROR] git working tree has uncommitted or untracked files: README.md" in err
    assert "CI checks the pushed commit" in err

    # Plain check stays a diagnosis: the same state is only a warning.
    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    assert "[WARNING] git working tree has uncommitted or untracked files: README.md" in capsys.readouterr().out


def test_release_check_rejects_a_scaffold_without_any_commit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = tmp_path / "n.e.k.o_plugin_fresh_demo"
    assert neko_plugin_cli.main(["init", "fresh_demo", "--output", str(plugin_dir)]) == 0

    assert _release_check(plugin_dir, tmp_path / "target") == 1
    assert "[ERROR] git working tree has uncommitted or untracked files: .agents/" in capsys.readouterr().err


def test_repository_diagnosis_skips_the_builtin_root_without_asking_for_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "neko"
    defaults = CliDefaults(root / "plugin", root / "target", root / "plugin/plugins", root / "profiles")
    plugin_dir = _make_plugin_dir(root / "plugin" / "plugins", "builtin_demo")
    monkeypatch.setattr(release_cmd.shutil, "which", lambda _name: None)

    issues = release_cmd._diagnose_repository(plugin_dir, defaults=defaults)
    assert len(issues) == 1
    assert issues[0][1].startswith("git checks are skipped for plugins in the built-in plugins root")
    # Outside the built-in root a missing git is still reported.
    other = _make_plugin_dir(tmp_path / "elsewhere", "other_demo")
    assert release_cmd._diagnose_repository(other, defaults=defaults) == [("warning", "git executable not found")]


def test_repository_diagnosis_only_warns_without_own_repository(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    defaults = neko_plugin_cli.resolve_default_paths()

    for release in (False, True):
        assert release_cmd._diagnose_repository(plugin_dir, defaults=defaults, release=release) == [
            ("warning", "plugin source directory does not have its own git repository")
        ]


def test_release_check_ignores_the_git_state_of_a_plugin_mounted_in_a_neko_tree(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch,
) -> None:
    # Market CI copies the plugin, together with any .git it carries, into
    # plugin/plugins/<id> of a N.E.K.O checkout; that copy is not a checkout to judge.
    source = tmp_path / "n.e.k.o_plugin_mounted_demo"
    assert neko_plugin_cli.main(["init", "mounted_demo", "--output", str(source)]) == 0
    mounted = tmp_path / "neko" / "plugin" / "plugins" / "mounted_demo"
    shutil.copytree(source, mounted)
    capsys.readouterr()
    from plugin.neko_plugin_cli.paths import CliDefaults
    root = tmp_path / "neko"
    monkeypatch.setattr(neko_plugin_cli, "resolve_default_paths", lambda: CliDefaults(
        root / "plugin", root / "target", root / "plugin/plugins", root / "profiles",
    ))

    assert _release_check(mounted, tmp_path / "target") == 0
    assert "uncommitted or untracked" not in capsys.readouterr().err


def test_check_skips_git_for_an_init_plugin_in_the_builtin_root(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch,
) -> None:
    # init leaves a git repository in plugin/plugins/<id>; git checks still
    # skip that root, so check must not claim the repository is missing.
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    root = tmp_path / "neko"
    monkeypatch.setattr(neko_plugin_cli, "resolve_default_paths", lambda: CliDefaults(
        root / "plugin", root / "target", root / "plugin/plugins", root / "profiles",
    ))
    plugin_dir = root / "plugin" / "plugins" / "builtin_demo"
    assert neko_plugin_cli.main(["init", "builtin_demo", "--output", str(plugin_dir)]) == 0
    assert (plugin_dir / ".git").is_dir()
    capsys.readouterr()

    assert neko_plugin_cli.main(["check", "builtin_demo"]) == 0
    out = capsys.readouterr().out
    assert "does not have its own git repository" not in out
    assert "git init" not in out
    assert "[WARNING] git checks are skipped for plugins in the built-in plugins root (plugin/plugins)" in out


def test_release_check_enforces_market_plugin_id_without_market_release(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _init_committed(tmp_path, "id_demo")
    plugin_toml = plugin_dir / "plugin.toml"
    plugin_toml.write_text(
        plugin_toml.read_text(encoding="utf-8").replace('id = "id_demo"', 'id = "IdDemo"'),
        encoding="utf-8",
    )
    _commit_all(plugin_dir)

    assert _release_check(plugin_dir, tmp_path / "target") == 1
    assert "Market plugin ID must match ^[a-z][a-z0-9_]*$, got IdDemo" in capsys.readouterr().err


def test_market_release_reads_origin_and_release_workflow_at_repository_root(tmp_path: Path) -> None:
    repo = tmp_path / "monorepo"
    plugin_dir = _make_plugin_dir(repo / "plugins")
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "release.yml").write_text("on: push\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/alice/n.e.k.o_plugin_cli_demo.git"],
        cwd=repo,
        check=True,
    )
    defaults = neko_plugin_cli.resolve_default_paths()

    root = release_cmd._repository_root(plugin_dir, defaults)
    assert root == repo.resolve()
    issues = release_cmd._diagnose_market_release(
        plugin_dir,
        repository_root=root,
        plugin_id="cli_demo",
        version="0.0.1",
        github_repository="",
        ref_name="v0.0.1",
    )
    assert [issue for issue in issues if issue[0] == "error"] == []


@pytest.mark.parametrize(
    ("remote", "expected"),
    [
        ("https://user@github.com/o/n.e.k.o_plugin_a", "o/n.e.k.o_plugin_a"),
        ("https://x-access-token:abc@github.com/o/repo.git", "o/repo"),
        ("git@github.com:o/repo.git/", "o/repo"),
        ("ssh://user@github.com/o/repo.git", "o/repo"),
        ("https://github.com/o/n.e.k.o_plugin_a.git", "o/n.e.k.o_plugin_a"),
        ("https://user@evil.example/github.com/o/repo", None),
        ("https://a@b@github.com/o/repo", None),
    ],
)
def test_parse_github_repository_remote_accepts_userinfo(remote: str, expected: str | None) -> None:
    assert parse_github_repository_remote(remote) == expected


def test_load_toml_names_a_utf8_bom(tmp_path: Path) -> None:
    path = tmp_path / "plugin.toml"
    path.write_bytes(b"\xef\xbb\xbf[plugin]\nid = \"x\"\n")

    with pytest.raises(ValueError, match="starts with a UTF-8 BOM; save it as UTF-8 without BOM"):
        load_toml(path)


def test_validator_reads_gitignore_and_json_saved_with_a_bom(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "n.e.k.o_plugin_bom_demo"
    assert neko_plugin_cli.main(["init", "bom_demo", "--output", str(plugin_dir)]) == 0
    for relative in (".gitignore", ".vscode/settings.json"):
        path = plugin_dir / relative
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())

    messages = [message for _severity, message in validate_plugin_dir(plugin_dir, strict=True)]
    assert not [message for message in messages if message.startswith(".gitignore should include")]
    assert not [message for message in messages if ".vscode/settings.json" in message]


def test_scaffold_has_no_lifecycle_warnings(tmp_path: Path) -> None:
    # Lifecycle hooks are optional at runtime (plugin/core/host.py runs them only when defined).
    plugin_dir = tmp_path / "n.e.k.o_plugin_quiet_demo"
    assert neko_plugin_cli.main(["init", "quiet_demo", "--output", str(plugin_dir)]) == 0

    assert not [message for _severity, message in validate_plugin_dir(plugin_dir, strict=True) if "@lifecycle" in message]


def test_release_check_runs_out_of_tree_tests_like_ci(tmp_path: Path) -> None:
    plugin_dir = _init_committed(tmp_path, "pytest_demo")
    tests_dir = plugin_dir / "tests"
    entry = (plugin_dir / "plugin.toml").read_text(encoding="utf-8").split('entry = "', 1)[1].split('"', 1)[0]
    module, class_name = entry.split(":")
    canonical = module.removeprefix("plugin.")
    (plugin_dir / "helper.py").write_text("VALUE = object()\n", encoding="utf-8")
    # Both names must resolve identically even during initial conftest loading.
    (tests_dir / "conftest.py").write_text(
        "import importlib\n"
        f"assert importlib.import_module('{module}') is importlib.import_module('{canonical}')\n"
        f"assert importlib.import_module('{module}.helper') is importlib.import_module('{canonical}.helper')\n",
        encoding="utf-8",
    )
    (tests_dir / "test_ci_alignment.py").write_text(
        f"from {module} import {class_name}\n\n\n"
        "async def test_async_runs_in_auto_mode():\n"
        f"    assert {class_name}\n",
        encoding="utf-8",
    )
    _commit_all(plugin_dir)

    assert (
        neko_plugin_cli.main(
            ["check", str(plugin_dir), "--release", "--target-dir", str(tmp_path / "target")]
        )
        == 0
    )
    # Nothing was written into the N.E.K.O checkout to make the import work.
    assert not (neko_plugin_cli.resolve_default_paths().plugins_root / "pytest_demo").exists()


@pytest.mark.parametrize("location", ["plugins_root", "own_directory"])
def test_plugin_tests_import_their_own_vendor_wherever_the_plugin_is(tmp_path, monkeypatch, location):
    plugin_root = tmp_path / "checkout" / "plugin"
    plugins_root = plugin_root / "plugins"
    defaults = CliDefaults(plugin_root, tmp_path / "target", plugins_root, tmp_path / "profiles")
    parent = plugins_root if location == "plugins_root" else tmp_path / "elsewhere"
    plugin_dir = parent / "vendor_demo"
    for owner, package in ((plugin_dir, "neko_vendored_probe"), (plugins_root / "sibling", "neko_sibling_probe")):
        (owner / "vendor").mkdir(parents=True)
        (owner / "vendor" / f"{package}.py").write_text(f"OWNER = {owner.name!r}\n", encoding="utf-8")
    tests_dir = plugin_dir / "tests"
    tests_dir.mkdir()
    # Already while conftest.py loads, as a plugin module may import it at the top.
    (tests_dir / "conftest.py").write_text("import neko_vendored_probe  # noqa: F401\n", encoding="utf-8")
    (tests_dir / "test_vendor.py").write_text(
        "import importlib.util\nimport logging\n\nimport neko_vendored_probe\n\n\n"
        "def test_only_the_own_vendor_is_importable():\n"
        "    assert neko_vendored_probe.OWNER == 'vendor_demo'\n"
        "    assert importlib.util.find_spec('neko_sibling_probe') is None\n\n\n"
        "def test_the_import_hook_opened_no_log_file():\n"
        "    handlers = [h for name in logging.root.manager.loggerDict for h in logging.getLogger(name).handlers]\n"
        "    assert not [h for h in handlers if isinstance(h, logging.FileHandler)]\n",
        encoding="utf-8",
    )
    # The stand-in checkout holds no N.E.K.O code; the test run finds it here.
    monkeypatch.setenv("PYTHONPATH", str(neko_plugin_cli.resolve_default_paths().repo_root))

    assert release_cmd._run_tests(plugin_dir, plugin_id="vendor_demo", defaults=defaults, skip_tests=False) == "passed"


def _stand_in_checkout(tmp_path, monkeypatch) -> CliDefaults:
    """A checkout with only a pytest.ini; the test run finds the N.E.K.O code here."""
    root = tmp_path / "checkout"
    (root / "plugin" / "plugins").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    # Added to what is there: that is how the real-data write guard reaches the run.
    paths = [str(neko_plugin_cli.resolve_default_paths().repo_root), os.environ["PYTHONPATH"]]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    return CliDefaults(root / "plugin", tmp_path / "target", root / "plugin" / "plugins", tmp_path / "profiles")


def test_tests_of_a_plugin_in_its_own_directory_do_not_look_at_the_directories_around_it(tmp_path, monkeypatch):
    defaults = _stand_in_checkout(tmp_path, monkeypatch)
    plugin_dir = tmp_path / "elsewhere" / "demo"
    (plugin_dir / "tests").mkdir(parents=True)
    (plugin_dir / "tests" / "test_demo.py").write_text("def test_demo():\n    pass\n", encoding="utf-8")
    # Stands for a system directory, or one that another program is deleting:
    # pytest looks for __init__.py in each directory it collects, and that raises.
    (tmp_path / "elsewhere" / "unreadable").mkdir()
    probe_dir = tmp_path / "probe"
    probe_dir.mkdir()
    (probe_dir / "neko_unreadable_probe.py").write_text(
        "import pytest\n\n\n"
        "@pytest.hookimpl(tryfirst=True)\n"
        "def pytest_collect_directory(path):\n"
        "    if path.name == 'unreadable':\n"
        "        raise OSError(f'cannot read {path}')\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([os.environ["PYTHONPATH"], str(probe_dir)]))
    monkeypatch.setenv("PYTEST_PLUGINS", "neko_unreadable_probe")

    assert release_cmd._run_tests(plugin_dir, plugin_id="demo", defaults=defaults, skip_tests=False) == "passed"


# The checkout may also hold the plugin under its Market repository name.
@pytest.mark.parametrize("directory", ["demo", "n.e.k.o_plugin_demo"])
def test_tests_of_a_plugin_in_the_checkout_load_the_checkout_conftest(tmp_path, monkeypatch, directory):
    defaults = _stand_in_checkout(tmp_path, monkeypatch)
    # The real one turns usage reporting off and blocks writes to the user's data.
    (defaults.plugin_root / "conftest.py").write_text(
        "import os\n\nos.environ['NEKO_CHECKOUT_CONFTEST_PROBE'] = 'loaded'\n", encoding="utf-8"
    )
    tests_dir = defaults.plugins_root / directory / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_demo.py").write_text(
        "import os\n\n\n"
        "def test_demo():\n"
        "    assert os.environ.get('NEKO_CHECKOUT_CONFTEST_PROBE') == 'loaded'\n",
        encoding="utf-8",
    )

    assert (
        release_cmd._run_tests(tests_dir.parent, plugin_id="demo", defaults=defaults, skip_tests=False) == "passed"
    )


def test_external_repository_can_use_a_plugin_plugins_subdirectory(tmp_path):
    from plugin.neko_plugin_cli.commands import release_cmd
    root = tmp_path / "external"
    source = root / "plugin" / "plugins" / "demo"
    source.mkdir(parents=True)
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    defaults = neko_plugin_cli.resolve_default_paths()
    assert release_cmd._repository_root(source, defaults) == root.resolve()


def test_external_test_import_hook_does_not_require_a_checkout_pytest_ini(tmp_path, monkeypatch):
    from plugin.neko_plugin_cli.commands import release_cmd
    from plugin.neko_plugin_cli.paths import CliDefaults
    source = tmp_path / "demo"
    (source / "tests").mkdir(parents=True)
    root = tmp_path / "checkout"
    root.mkdir()
    defaults = CliDefaults(root / "plugin", root / "target", root / "plugin/plugins", root / "profiles")
    calls = []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "")
    monkeypatch.setattr(release_cmd.subprocess, "run", run)
    assert release_cmd._run_tests(source, plugin_id="demo", defaults=defaults, skip_tests=False) == "passed"
    command, kwargs = calls[0]
    assert "-c" not in command
    assert command[command.index("-p") + 1] == "plugin.neko_plugin_cli.plugin_import_alias"
    assert kwargs["env"][release_cmd.PLUGIN_SOURCE_ENV] == str(source)


def test_run_tests_uses_the_packaged_test_config(tmp_path, monkeypatch):
    source = tmp_path / "demo"
    (source / "tests").mkdir(parents=True)
    config = tmp_path / "tools" / "pytest.ini"
    config.parent.mkdir()
    config.write_text("[pytest]\n", encoding="utf-8")
    monkeypatch.setenv("NEKO_PLUGIN_TEST_CONFIG", str(config))
    monkeypatch.delenv("NEKO_DO_NOT_TRACK")
    root = tmp_path / "checkout"
    (root / "pytest.ini").parent.mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    defaults = CliDefaults(root / "plugin", root / "target", root / "plugin/plugins", root / "profiles")
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "")

    monkeypatch.setattr(release_cmd.subprocess, "run", run)
    assert release_cmd._run_tests(source, plugin_id="demo", defaults=defaults, skip_tests=False) == "passed"
    command, kwargs = calls[0]
    assert command[command.index("-c") + 1] == str(config)
    assert command[command.index("--rootdir") + 1] == str(source)
    # The packaged CLI ships no tests/, which plugin/conftest.py loads its guards from.
    assert "plugin.conftest" not in command
    assert kwargs["env"]["NEKO_DO_NOT_TRACK"] == "1"


_PLUGIN_OBJECT = """
from plugin.sdk.plugin import NekoPluginBase


class Ctx:
    plugin_id = "guard_demo"
    logger = None

    def __init__(self, config_path):
        self.config_path = config_path


def make_plugin(tmp_path):
    manifest = tmp_path / "plugin.toml"
    manifest.write_text('[plugin]\\nid = "guard_demo"\\n', encoding="utf-8")
    return NekoPluginBase(Ctx(manifest))


def save(plugin):
    target = plugin.data_path("notes.txt")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("from a test", encoding="utf-8")
"""


@pytest.fixture
def user_data(tmp_path, monkeypatch):
    """A directory that plays the user's real data root for the test runs of a plugin."""
    from tests import real_data_write_guard

    core = real_data_write_guard.core
    home = tmp_path / "home"
    root = home / "Library" / "Application Support" / "N.E.K.O"
    root.mkdir(parents=True)
    # Where the SDK looks for it on Windows and on Linux.
    monkeypatch.setenv("LOCALAPPDATA", str(root.parent))
    monkeypatch.setenv("XDG_DATA_HOME", str(root.parent))
    if sys.platform == "darwin":
        # There it goes by the home directory. Elsewhere that stays the real one:
        # the guard knows the log directory in it, and would not know a made-up one.
        monkeypatch.setenv("HOME", str(home))
    # A shell started from the app has these.
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(root))
    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(root))
    monkeypatch.setenv(core.ROOTS_ENV, core.encode_roots([*core.roots(), core.normalize(root)]))
    return root


def _run_guard_demo(tmp_path: Path, test: str) -> str:
    plugin_dir = tmp_path / "guard_demo"
    (plugin_dir / "tests").mkdir(parents=True)
    (plugin_dir / "tests" / "test_guard.py").write_text(_PLUGIN_OBJECT + test, encoding="utf-8")
    return release_cmd._run_tests(
        plugin_dir, plugin_id="guard_demo", defaults=neko_plugin_cli.resolve_default_paths(), skip_tests=False
    )


def test_plugin_tests_outside_the_checkout_cannot_write_real_data(tmp_path, user_data, capsys):
    # The write fails the test even when the plugin hides the error.
    with pytest.raises(RuntimeError, match="tests failed"):
        _run_guard_demo(
            tmp_path,
            "\n\ndef test_saves(tmp_path):\n"
            "    try:\n        save(make_plugin(tmp_path))\n"
            "    except OSError:\n        pass\n",
        )
    assert list(user_data.iterdir()) == []
    error = capsys.readouterr().err
    assert str(user_data).casefold() in error.casefold()
    assert 'monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))' in error


def test_plugin_tests_outside_the_checkout_may_log_and_save_to_tmp_path(tmp_path, user_data):
    assert (
        _run_guard_demo(
            tmp_path,
            "\n\ndef test_logs(tmp_path):\n"
            "    make_plugin(tmp_path).logger.info('hello')\n"
            "\n\ndef test_saves(tmp_path, monkeypatch):\n"
            "    monkeypatch.setenv('NEKO_STORAGE_SELECTED_ROOT', str(tmp_path))\n"
            "    plugin = make_plugin(tmp_path)\n"
            "    save(plugin)\n"
            "    assert plugin.data_path('notes.txt').is_relative_to(tmp_path)\n",
        )
        == "passed"
    )
    assert list(user_data.iterdir()) == []


@pytest.mark.parametrize("in_checkout", [False, True])
def test_a_plugin_conftest_may_log_while_it_is_imported(tmp_path, monkeypatch, user_data, in_checkout):
    defaults = _stand_in_checkout(tmp_path, monkeypatch) if in_checkout else neko_plugin_cli.resolve_default_paths()
    plugin_dir = (defaults.plugins_root if in_checkout else tmp_path) / "guard_demo"
    (plugin_dir / "tests").mkdir(parents=True)
    # As a package, pytest imports it under the name "tests", which N.E.K.O's own must not hold.
    (plugin_dir / "tests" / "__init__.py").touch()
    (plugin_dir / "tests" / "conftest.py").write_text(
        "from plugin.logging_config import get_logger\n\nget_logger('guard_demo').info('hello')\n", encoding="utf-8"
    )
    (plugin_dir / "tests" / "test_demo.py").write_text("def test_demo():\n    pass\n", encoding="utf-8")

    assert (
        release_cmd._run_tests(plugin_dir, plugin_id="guard_demo", defaults=defaults, skip_tests=False) == "passed"
    )
    assert list(user_data.iterdir()) == []


def test_test_import_hook_exposes_the_plugin_vendor_directory(tmp_path, monkeypatch):
    import sys

    from plugin.neko_plugin_cli import plugin_import_alias

    source = tmp_path / "demo"
    vendor = source / "vendor"
    vendor.mkdir(parents=True)
    monkeypatch.setenv(plugin_import_alias.PLUGIN_SOURCE_ENV, str(source))
    monkeypatch.setenv(plugin_import_alias.PLUGIN_ID_ENV, "demo")
    monkeypatch.setattr(plugin_import_alias, "install_source_imports", lambda *a: None)
    monkeypatch.setattr(plugin_import_alias, "ensure_plugins_namespace", lambda *a: None)
    monkeypatch.delitem(sys.modules, "plugins", raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))

    plugin_import_alias.pytest_load_initial_conftests()

    assert sys.path[0] == str(vendor)


def test_test_import_hook_leaves_a_mounted_plugin_to_the_ordinary_import(tmp_path, monkeypatch):
    import sys

    from plugin.neko_plugin_cli import plugin_import_alias

    source = tmp_path / "plugin" / "plugins" / "demo"
    (source / "vendor").mkdir(parents=True)
    hook = tmp_path / "plugin" / "neko_plugin_cli" / "plugin_import_alias.py"
    monkeypatch.setattr(plugin_import_alias, "__file__", str(hook))
    monkeypatch.setenv(plugin_import_alias.PLUGIN_SOURCE_ENV, str(source))
    monkeypatch.setenv(plugin_import_alias.PLUGIN_ID_ENV, "demo")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    finders = list(sys.meta_path)

    plugin_import_alias.pytest_load_initial_conftests()

    assert sys.path[0] == str(source / "vendor")
    # plugin.plugins.demo is already this directory, as in the plugin process.
    assert sys.meta_path == finders


def _validate_with_extra_toml(tmp_path: Path, extra: str) -> list[tuple[str, str]]:
    plugin_dir = _make_plugin_dir(tmp_path)
    plugin_toml_path = plugin_dir / "plugin.toml"
    plugin_toml_path.write_text(
        plugin_toml_path.read_text(encoding="utf-8").replace(
            "[plugin_runtime]",
            f"{extra}\n\n[plugin_runtime]",
            1,
        ),
        encoding="utf-8",
    )
    return validate_plugin_dir(plugin_dir, strict=True)


@pytest.mark.parametrize("backend", ["file", "memory", "off", "File", ""])
def test_validate_plugin_dir_accepts_runtime_plugin_state_backends(tmp_path: Path, backend: str) -> None:
    issues = _validate_with_extra_toml(tmp_path, f'[plugin_state]\nbackend = "{backend}"')

    assert not any("[plugin_state].backend" in message for _level, message in issues)


@pytest.mark.parametrize("backend", ["sqlite", "disabled"])
def test_validate_plugin_dir_rejects_plugin_state_backend_runtime_refuses(tmp_path: Path, backend: str) -> None:
    issues = _validate_with_extra_toml(tmp_path, f'[plugin_state]\nbackend = "{backend}"')

    assert ("error", "[plugin_state].backend must be one of: file, memory, off") in issues


def test_plugin_state_backends_match_sdk_runtime() -> None:
    from plugin.sdk.shared.models.exceptions import InvalidArgumentError
    from plugin.sdk.shared.storage.state import PluginStatePersistence

    for backend in ("file", "memory", "off", "File", ""):
        PluginStatePersistence.normalize_backend(backend)
    for backend in ("sqlite", "disabled"):
        with pytest.raises(InvalidArgumentError):
            PluginStatePersistence.normalize_backend(backend)


@pytest.mark.parametrize("persist_mode", ["auto", "manual", "off"])
def test_validate_plugin_dir_accepts_runtime_plugin_state_persist_modes(tmp_path: Path, persist_mode: str) -> None:
    issues = _validate_with_extra_toml(tmp_path, f'[plugin_state]\npersist_mode = "{persist_mode}"')

    assert not any("[plugin_state].persist_mode" in message for _level, message in issues)


@pytest.mark.parametrize("persist_mode", ["always", "disabled", "Auto"])
def test_validate_plugin_dir_rejects_plugin_state_persist_mode_runtime_ignores(
    tmp_path: Path, persist_mode: str
) -> None:
    issues = _validate_with_extra_toml(tmp_path, f'[plugin_state]\npersist_mode = "{persist_mode}"')

    errors = [message for level, message in issues if level == "error" and "[plugin_state].persist_mode" in message]
    assert len(errors) == 1
    assert errors[0].split("\n")[0] == "[plugin_state].persist_mode must be one of: auto, manual, off"


@pytest.mark.parametrize(("persist_mode", "replacement"), [("always", "auto"), ("disabled", "off")])
def test_plugin_state_persist_mode_error_adds_eight_locale_migration_hint(
    tmp_path: Path, persist_mode: str, replacement: str
) -> None:
    issues = _validate_with_extra_toml(tmp_path, f'[plugin_state]\npersist_mode = "{persist_mode}"')

    (message,) = [m for level, m in issues if level == "error" and "[plugin_state].persist_mode" in m]
    lines = message.split("\n")
    assert lines[0] == "[plugin_state].persist_mode must be one of: auto, manual, off"
    hint = dict(line.strip().split(": ", 1) for line in lines[1:])
    assert list(hint) == ["en", "zh-CN", "zh-TW", "ja", "ko", "ru", "es", "pt"]
    assert hint["en"] == f'use "{replacement}" instead of "{persist_mode}"'
    assert all(f'"{replacement}"' in text and f'"{persist_mode}"' in text for text in hint.values())


def test_plugin_state_persist_mode_error_without_migration_is_one_line(tmp_path: Path) -> None:
    issues = _validate_with_extra_toml(tmp_path, '[plugin_state]\npersist_mode = "Auto"')

    assert ("error", "[plugin_state].persist_mode must be one of: auto, manual, off") in issues


def test_validate_plugin_dir_accepts_plugin_models_tables(tmp_path: Path) -> None:
    baseline = validate_plugin_dir(_make_plugin_dir(tmp_path / "baseline"), strict=True)
    issues = _validate_with_extra_toml(
        tmp_path,
        '[plugin.models.summary]\nlabel = "Summary"\ndescription = "Summarizes notes"\n'
        'required = false\ncapabilities = ["text"]\n\n[plugin.models.vision]\nlabel = "Vision"',
    )

    assert issues == baseline
    assert not any("models" in message for _level, message in issues)


_MODELS_REJECTED_SUFFIX = " is rejected by the plugin model schema: "


def _models_errors(issues: list[tuple[str, str]]) -> dict[str, str]:
    """Map each [plugin.models] error's label to its full message."""
    return {
        message.split("\n")[0].split(_MODELS_REJECTED_SUFFIX)[0]: message
        for level, message in issues
        if level == "error" and _MODELS_REJECTED_SUFFIX in message.split("\n")[0]
    }


@pytest.mark.parametrize(
    ("extra", "label"),
    [
        ("[plugin.models]\nsummary = \"text\"", "[plugin.models.summary]"),
        ("[plugin.models.summary]\nlabel = 1", "[plugin.models.summary].label"),
        ("[plugin.models.summary]\nlabel = \"S\"\ndescription = []", "[plugin.models.summary].description"),
        ("[plugin.models.summary]\nlabel = \"S\"\nrequired = \"false\"", "[plugin.models.summary].required"),
        ("[plugin.models.summary]\nlabel = \"S\"\ncapabilities = \"text\"", "[plugin.models.summary].capabilities"),
        ("[plugin.models.summary]\nlabel = \"S\"\ncapabilities = [\"text\", 1]", "[plugin.models.summary].capabilities[1]"),
        # Rejected by the server schema beyond plain types.
        ("[plugin.models.summary]\nlabel = \"S\"\nrequried = false", "[plugin.models.summary].requried"),
        ("[plugin.models.summary]\ndescription = \"no label\"", "[plugin.models.summary].label"),
        ("[plugin.models.summary]\nlabel = \"\"", "[plugin.models.summary].label"),
        ("[plugin.models.summary]\nlabel = \" S \"", "[plugin.models.summary].label"),
        ("[plugin.models.summary]\nlabel = \"S\"\ncapabilities = [\"vision\"]", "[plugin.models.summary].capabilities[0]"),
        ("[plugin.models.summary]\nlabel = \"S\"\ncapabilities = [\"text\", \"text\"]", "[plugin.models.summary].capabilities"),
        ("[plugin.models.Summary]\nlabel = \"S\"", "[plugin.models.Summary] (usage id)"),
        ("[plugin.models.\"my-model\"]\nlabel = \"S\"", "[plugin.models.my-model] (usage id)"),
        # A key TOML would not take bare is quoted, so it does not read as a nested table.
        ("[plugin.models.\"a.b\"]\nlabel = \"S\"", '[plugin.models."a.b"] (usage id)'),
        (f"[plugin.models.{'a' * 65}]\nlabel = \"S\"", f"[plugin.models.{'a' * 65}] (usage id)"),
    ],
)
def test_validate_plugin_dir_rejects_what_the_plugin_model_schema_rejects(
    tmp_path: Path, extra: str, label: str
) -> None:
    issues = _validate_with_extra_toml(tmp_path, extra)

    errors = _models_errors(issues)
    assert list(errors) == [label]
    lines = errors[label].split("\n")
    assert [line.strip().split(": ", 1)[0] for line in lines[1:]] == ["zh-CN", "zh-TW", "ja", "ko", "ru", "es", "pt"]
    assert all(label in line for line in lines)
    assert not any("is not a recognized" in m and "models" in m for _level, m in issues)


def test_validate_plugin_dir_rejects_non_table_plugin_models(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    plugin_toml_path = plugin_dir / "plugin.toml"
    plugin_toml_path.write_text(
        plugin_toml_path.read_text(encoding="utf-8").replace("[plugin]\n", "[plugin]\nmodels = 1\n", 1),
        encoding="utf-8",
    )

    issues = validate_plugin_dir(plugin_dir, strict=True)

    assert list(_models_errors(issues)) == ["[plugin.models]"]


def test_validate_plugin_dir_accepts_plugin_database_table(tmp_path: Path) -> None:
    baseline = validate_plugin_dir(_make_plugin_dir(tmp_path / "baseline"), strict=True)
    issues = _validate_with_extra_toml(tmp_path, '[plugin.database]\nenabled = true\nname = "notes.db"')

    assert issues == baseline
    assert not any("database" in message for _level, message in issues)


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ("[plugin.database]\nname = 5", ("error", "[plugin.database].name must be a string")),
        ("[plugin.database]\nenabled = 3", ("error", "[plugin.database].enabled must be a boolean")),
        ("[plugin_state]\nbackend = 1", ("error", "[plugin_state].backend must be one of: file, memory, off")),
    ],
)
def test_validate_plugin_dir_rejects_non_string_storage_values(
    tmp_path: Path, extra: str, expected: tuple[str, str]
) -> None:
    assert expected in _validate_with_extra_toml(tmp_path, extra)


def test_validate_plugin_dir_rejects_non_table_plugin_database(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    plugin_toml_path = plugin_dir / "plugin.toml"
    plugin_toml_path.write_text(
        plugin_toml_path.read_text(encoding="utf-8").replace(
            'type = "plugin"', 'type = "plugin"\ndatabase = "plugin.db"', 1
        ),
        encoding="utf-8",
    )

    assert ("error", "[plugin.database] must be a table") in validate_plugin_dir(plugin_dir, strict=True)


@pytest.mark.parametrize(
    "name",
    ["../escape.db", "sub/notes.db", ".", "C:notes.db", "C:\\\\notes.db", "notes?.db", "a|b.db", "CON", "nul.db", "com1.db", "COM\u00b9.db", "lpt\u00b2.db", "CONIN$", "notes.db.", "notes.db "],
)
def test_validate_plugin_dir_rejects_plugin_database_name_runtime_refuses(tmp_path: Path, name: str) -> None:
    from plugin.sdk.shared.storage.database import PluginDatabase

    if name in {"../escape.db", "sub/notes.db", ".", "C:\\\\notes.db"}:  # refused by the SDK on every OS
        with pytest.raises(ValueError):
            PluginDatabase._normalize_db_name(name)

    issues = _validate_with_extra_toml(tmp_path, f'[plugin.database]\nname = "{name}"')

    (message,) = [m for level, m in issues if level == "error" and "[plugin.database].name" in m]
    lines = message.split("\n")
    assert lines[0].startswith("[plugin.database].name must be a plain file name that also works on Windows")
    assert [line.strip().split(":", 1)[0] for line in lines[1:]] == ["zh-CN", "zh-TW", "ja", "ko", "ru", "es", "pt"]
    assert all(line.strip().split(": ", 1)[1].startswith("[plugin.database].name") for line in lines[1:])


@pytest.mark.parametrize("name", ["", "notes.db", "console.db", "com10.db", "lpt.db"])
def test_validate_plugin_dir_accepts_windows_safe_plugin_database_name(tmp_path: Path, name: str) -> None:
    issues = _validate_with_extra_toml(tmp_path, f'[plugin.database]\nname = "{name}"')

    assert not any("[plugin.database]" in message for _level, message in issues)


def test_validate_plugin_dir_warns_unknown_plugin_database_key(tmp_path: Path) -> None:
    issues = _validate_with_extra_toml(tmp_path, '[plugin.database]\nenabled = true\npath = "x.db"')

    assert ("warning", "[plugin.database].path is not a recognized plugin.toml field") in issues


@pytest.mark.parametrize("table", ["plugin.database", "plugin.store"])
@pytest.mark.parametrize("enabled", ['"false"', '"no"'])
def test_validate_plugin_dir_rejects_string_storage_enabled(tmp_path: Path, table: str, enabled: str) -> None:
    issues = _validate_with_extra_toml(tmp_path, f"[{table}]\nenabled = {enabled}")

    assert (
        "error",
        f"[{table}].enabled must be true/false, not a string; the SDK reads any non-empty string as true",
    ) in issues


@pytest.mark.parametrize("table", ["plugin.database", "plugin.store"])
@pytest.mark.parametrize("enabled", ["true", "false"])
def test_validate_plugin_dir_accepts_boolean_storage_enabled(tmp_path: Path, table: str, enabled: str) -> None:
    issues = _validate_with_extra_toml(tmp_path, f"[{table}]\nenabled = {enabled}")

    assert not any(f"[{table}]" in message for _level, message in issues)


@pytest.mark.parametrize("backend", ["file", "sqlite", "anything"])
def test_validate_plugin_dir_warns_plugin_store_backend_is_not_read(tmp_path: Path, backend: str) -> None:
    issues = _validate_with_extra_toml(tmp_path, f'[plugin.store]\nenabled = true\nbackend = "{backend}"')

    store_issues = [(level, message) for level, message in issues if "[plugin.store]" in message]
    assert len(store_issues) == 1
    level, message = store_issues[0]
    assert level == "warning"
    lines = message.split("\n")
    assert lines[0] == "[plugin.store].backend is not read by the runtime and has no effect"
    assert [line.strip().split(":", 1)[0] for line in lines[1:]] == ["zh-CN", "zh-TW", "ja", "ko", "ru", "es", "pt"]
    assert all(line.strip().split(": ", 1)[1].startswith("[plugin.store].backend") for line in lines[1:])


@pytest.fixture(autouse=True)
def _isolate_git_from_the_calling_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every git subprocess here on the repository around its cwd.

    Like repo_state.git_output: inherited GIT_DIR / GIT_WORK_TREE (e.g. when
    pytest runs from a git hook) would point them at another repository.
    Tests that need these variables set them explicitly.
    """
    from plugin.neko_plugin_cli.git_env import REPOSITORY_ENV_VARS

    for name in REPOSITORY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def _plugin_with_ignored_links(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, junction: bool) -> Path:
    """An own-repository plugin with a link in a gitignored node_modules/ and one outside it.

    ``junction`` fakes Windows junctions (real directories only readlink
    reveals, as on Python 3.11) instead of creating symlinks.
    """
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plugin_dir = _init_committed(tmp_path, "ignored_links")
    with (plugin_dir / ".gitignore").open("a", encoding="utf-8") as gitignore:
        gitignore.write("node_modules/\n")
    _commit_all(plugin_dir)
    target = tmp_path / "shared"
    target.mkdir()
    ignored = plugin_dir / "node_modules" / ".pnpm" / "pkg"
    tracked = plugin_dir / "assets" / "pkg"
    ignored.parent.mkdir(parents=True)
    tracked.parent.mkdir(parents=True)
    if junction:
        ignored.mkdir()
        tracked.mkdir()
        real_readlink = os.readlink

        def readlink(path, *args, **kwargs):
            if Path(path) in {ignored, tracked}:
                return str(target)
            return real_readlink(path, *args, **kwargs)

        monkeypatch.setattr(os, "readlink", readlink)
    else:
        # The ignored link is a file link: the build would not follow a
        # directory symlink, so the scan would not count one.
        (target / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
        try:
            ignored.symlink_to(target / "index.js")
            tracked.symlink_to(target, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks are not available here")
    return plugin_dir


@pytest.mark.parametrize("junction", [False, True], ids=["symlink", "junction"])
def test_link_scan_skips_paths_git_ignores(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    junction: bool,
) -> None:
    plugin_dir = _plugin_with_ignored_links(tmp_path, monkeypatch, junction=junction)

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 1
    captured = capsys.readouterr()
    # A checkout never holds node_modules/, so only the other link is an error.
    assert f"plugin source must not contain symbolic links: {Path('assets/pkg')}\n" in captured.err
    assert "node_modules" not in captured.err
    # Not hidden either: a local build would still package it.
    assert (
        f"[WARNING] 1 symbolic link(s) in gitignored paths ({Path('node_modules/.pnpm/pkg')}): "
        "Market CI will not see them, but a local neko-plugin build may copy their targets"
    ) in captured.out
    assert _release_check(plugin_dir, tmp_path / "target") == 1
    assert str(Path("node_modules/.pnpm/pkg")) in capsys.readouterr().err


def test_link_scan_still_reports_a_tracked_link_that_matches_an_ignore_rule(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _plugin_with_ignored_links(tmp_path, monkeypatch, junction=False)
    (plugin_dir / "assets" / "pkg").unlink()
    # Force-added: the checkout CI scans holds it despite the ignore rule.
    subprocess.run(["git", "add", "-f", "node_modules/.pnpm/pkg"], cwd=plugin_dir, check=True, capture_output=True)

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 1
    err = capsys.readouterr().err
    assert f"plugin source must not contain symbolic links: {Path('node_modules/.pnpm/pkg')}\n" in err


def test_nested_plugin_skips_only_ignored_build_excluded_links(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    root = tmp_path / "neko"
    defaults = CliDefaults(root / "plugin", root / "target", root / "plugin/plugins", root / "profiles")
    monkeypatch.setattr(neko_plugin_cli, "resolve_default_paths", lambda: defaults)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    plugin_dir = defaults.plugins_root / "nested_demo"
    assert neko_plugin_cli.main(["init", "nested_demo", "--output", str(plugin_dir)]) == 0
    with (plugin_dir / ".gitignore").open("a", encoding="utf-8") as gitignore:
        gitignore.write("frontend/node_modules/\n")
    with (plugin_dir / "pyproject.toml").open("a", encoding="utf-8") as pyproject:
        pyproject.write('\n[tool.neko.build]\nexclude_dirs = ["frontend"]\n')
    _commit_all(plugin_dir)
    link = plugin_dir / "frontend/node_modules/.bin/tool"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(plugin_dir / "README.md")
    except OSError:
        pytest.skip("symlinks are not available here")
    capsys.readouterr()

    assert neko_plugin_cli.main(["check", "nested_demo"]) == 0
    assert "symbolic link" not in capsys.readouterr().out
    assert _release_check(plugin_dir, root / "target") == 0
    with zipfile.ZipFile(root / "target/nested_demo.neko-plugin") as archive:
        assert not any("/frontend/" in name for name in archive.namelist())

    # A tracked link reaches the checkout even when the build excludes it.
    subprocess.run(["git", "add", "-f", str(link)], cwd=plugin_dir, check=True)
    for args in (["check", "nested_demo"], ["check", "-r", "nested_demo"]):
        assert neko_plugin_cli.main(args) == 1
        assert str(link.relative_to(plugin_dir)) in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "content"),
    [
        # The build copies uv.lock (and pyproject.toml) whatever its rules say.
        ("uv.lock", "SECRET-OUTSIDE-BYTES\n"),
        # The build writes config.example.toml into the package's profile.
        ("config.example.toml", '[nested_demo]\napi_key = "SECRET-OUTSIDE-BYTES"\n'),
    ],
)
def test_nested_plugin_still_counts_an_ignored_excluded_link_the_build_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    content: str,
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    root = tmp_path / "neko"
    defaults = CliDefaults(root / "plugin", root / "target", root / "plugin/plugins", root / "profiles")
    monkeypatch.setattr(neko_plugin_cli, "resolve_default_paths", lambda: defaults)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    plugin_dir = defaults.plugins_root / "nested_demo"
    assert neko_plugin_cli.main(["init", "nested_demo", "--output", str(plugin_dir)]) == 0
    with (plugin_dir / ".gitignore").open("a", encoding="utf-8") as gitignore:
        gitignore.write(f"{name}\n")
    with (plugin_dir / "pyproject.toml").open("a", encoding="utf-8") as pyproject:
        pyproject.write(f'\n[tool.neko.build]\nexclude_files = ["{name}"]\n')
    # init writes config.example.toml: drop it so git never tracks the path.
    (plugin_dir / name).unlink(missing_ok=True)
    _commit_all(plugin_dir)
    outside = tmp_path / f"outside-{name}"
    outside.write_text(content, encoding="utf-8")
    try:
        (plugin_dir / name).symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not available here")
    capsys.readouterr()

    assert neko_plugin_cli.main(["check", "nested_demo"]) == 0
    assert f"1 symbolic link(s) in gitignored paths ({name})" in capsys.readouterr().out
    assert _release_check(plugin_dir, root / "target") == 1
    assert f"plugin source must not contain symbolic links: {name}\n" in capsys.readouterr().err
    assert not (root / "target/nested_demo.neko-plugin").exists()


def test_link_scan_ignores_no_paths_without_a_nested_repository_in_the_builtin_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Market CI mounts a fresh checkout into the built-in root of a N.E.K.O
    # tree; that tree's (or the copy's) ignore rules say nothing about what
    # the plugin repository holds, so the scan covers everything there.
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "neko"
    defaults = CliDefaults(root / "plugin", root / "target", root / "plugin/plugins", root / "profiles")
    plugin_dir = _make_plugin_dir(root / "plugin" / "plugins", "mounted_links")
    (plugin_dir / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    try:
        (plugin_dir / "node_modules").mkdir()
        (plugin_dir / "node_modules" / "pkg").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available here")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)

    assert release_cmd._link_scan_ignored_paths(plugin_dir, defaults) == []
    issues = validate_plugin_dir(plugin_dir, ignored_paths=release_cmd._link_scan_ignored_paths(plugin_dir, defaults))
    assert ("error", f"plugin source must not contain symbolic links: {Path('node_modules/pkg')}") in issues


def test_ignored_untracked_paths_lists_ignored_directories_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from plugin.neko_plugin_cli.repo_state import ignored_untracked_paths

    if shutil.which("git") is None:
        pytest.skip("git is not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    repo = tmp_path / "repo"
    plugin_dir = repo / "plugins" / "demo"
    (plugin_dir / "node_modules" / "deep").mkdir(parents=True)
    (plugin_dir / "node_modules" / "deep" / "a.js").write_text("", encoding="utf-8")
    (plugin_dir / "kept.txt").write_text("", encoding="utf-8")
    (plugin_dir / "debug.log").write_text("", encoding="utf-8")
    (repo / "outside.log").write_text("", encoding="utf-8")
    (repo / ".gitignore").write_text("node_modules/\n*.log\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)

    assert sorted(ignored_untracked_paths(plugin_dir)) == ["debug.log", "node_modules/"]
    assert ignored_untracked_paths(tmp_path / "missing") is None


@pytest.mark.parametrize("junction", [False, True], ids=["symlink", "junction"])
def test_link_scan_skips_a_link_that_is_itself_ignored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    junction: bool,
) -> None:
    # A rule without a trailing slash also matches a link; a symlink and a
    # junction (a directory to git on Linux) at that path are skipped alike.
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plugin_dir = _init_committed(tmp_path, "ignored_link")
    with (plugin_dir / ".gitignore").open("a", encoding="utf-8") as gitignore:
        gitignore.write("shared_cache\n")
    _commit_all(plugin_dir)
    link = plugin_dir / "shared_cache"
    if junction:
        link.mkdir()
        real_readlink = os.readlink

        def readlink(path, *args, **kwargs):
            if Path(path) == link:
                return str(tmp_path)
            return real_readlink(path, *args, **kwargs)

        monkeypatch.setattr(os, "readlink", readlink)
        # Without the ignore rule the scan would report it.
        issues = []
        validate_cmd._check_symlink_tree(plugin_dir, issues)
        assert issues == [("error", "plugin source must not contain symbolic links: shared_cache")]
    else:
        # A file link: the build would not follow a directory symlink.
        (tmp_path / "cache.txt").write_text("cache\n", encoding="utf-8")
        try:
            link.symlink_to(tmp_path / "cache.txt")
        except OSError:
            pytest.skip("symlinks are not available here")

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    captured = capsys.readouterr()
    assert "symbolic links" not in captured.err
    assert "[WARNING] 1 symbolic link(s) in gitignored paths (shared_cache)" in captured.out


def test_release_check_still_rejects_a_link_in_an_ignored_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The release build packages the working tree, ignored paths included,
    # and would copy a link's target into the package: keep blocking it.
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plugin_dir = _init_committed(tmp_path, "release_links")
    with (plugin_dir / ".gitignore").open("a", encoding="utf-8") as gitignore:
        gitignore.write("local_cache/\n")
    _commit_all(plugin_dir)
    secret = tmp_path / "outside.txt"
    secret.write_text("outside the repository\n", encoding="utf-8")
    (plugin_dir / "local_cache").mkdir()
    try:
        (plugin_dir / "local_cache" / "config.txt").symlink_to(secret)
    except OSError:
        pytest.skip("symlinks are not available here")

    target = tmp_path / "target"
    assert _release_check(plugin_dir, target) == 1
    err = capsys.readouterr().err
    assert f"plugin source must not contain symbolic links: {Path('local_cache/config.txt')}" in err
    assert not any(target.glob("*.neko-plugin"))

    # Plain check, a preview of Market CI's fresh checkout, skips it.
    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    assert "symbolic links" not in capsys.readouterr().err

    # A regular file there still builds normally (the build does not honour
    # .gitignore), and nothing from outside the repository gets in.
    (plugin_dir / "local_cache" / "config.txt").unlink()
    # Bytes, not text: text mode would write \r\n on Windows.
    (plugin_dir / "local_cache" / "config.txt").write_bytes(b"local content\n")
    assert _release_check(plugin_dir, target) == 0
    with zipfile.ZipFile(target / "release_links.neko-plugin") as archive:
        assert archive.read("payload/plugins/release_links/local_cache/config.txt") == b"local content\n"
        assert not any(b"outside the repository" in archive.read(name) for name in archive.namelist())


def test_git_queries_ignore_an_inherited_repository_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.neko_plugin_cli.repo_state import ignored_untracked_paths

    if shutil.which("git") is None:
        pytest.skip("git is not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plugin_dir = tmp_path / "plugin"
    (plugin_dir / "assets").mkdir(parents=True)
    (plugin_dir / "assets" / "a.txt").write_text("", encoding="utf-8")
    # Another repository whose work tree contains the plugin and ignores
    # assets/, as when check runs from that repository's git hook. The plugin
    # itself is in no repository, so git must find none.
    outer = tmp_path / "outer"
    subprocess.run(["git", "init", "-q", str(outer)], check=True)
    (tmp_path / ".gitignore").write_text("assets/\n", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(outer / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))

    assert ignored_untracked_paths(plugin_dir) is None
    assert release_cmd._repository_root(plugin_dir, neko_plugin_cli.resolve_default_paths()) is None


def test_check_says_when_git_cannot_list_ignored_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_dir = _plugin_with_ignored_links(tmp_path, monkeypatch, junction=False)
    # e.g. the git timeout on a huge tree: everything is scanned, and said so.
    monkeypatch.setattr(release_cmd, "ignored_untracked_paths", lambda _dir: None)

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 1
    captured = capsys.readouterr()
    assert "could not read gitignored paths from git, so links inside them are reported as errors" in captured.out
    # Sorted, whatever order the filesystem lists them in.
    assert (
        "plugin source must not contain symbolic links: "
        f"{Path('assets/pkg')}, {Path('node_modules/.pnpm/pkg')}\n"
    ) in captured.err

    assert _release_check(plugin_dir, tmp_path / "target") == 1
    assert str(Path("node_modules/.pnpm/pkg")) in capsys.readouterr().err

    # No link to report: nothing to explain either.
    (plugin_dir / "assets" / "pkg").unlink()
    (plugin_dir / "node_modules" / ".pnpm" / "pkg").unlink()
    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    assert "could not read gitignored paths" not in capsys.readouterr().out


def test_link_scan_ignores_no_paths_when_the_repository_is_the_neko_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A custom plugins root inside the N.E.K.O checkout: the repository around
    # the plugin is N.E.K.O itself, not the plugin's own, so its rules don't count.
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "neko"
    defaults = CliDefaults(root / "plugin", root / "target", root / "my_plugins", root / "profiles")
    plugin_dir = _make_plugin_dir(root / "my_plugins", "checkout_links")
    (root / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    (plugin_dir / "node_modules").mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)

    assert release_cmd._repository_root(plugin_dir, defaults) is None
    assert release_cmd._link_scan_ignored_paths(plugin_dir, defaults) == []


def test_every_cli_git_call_ignores_an_inherited_repository_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # publish must tag and push the repository its checks looked at, also
    # when run from another repository's hook.
    from plugin.neko_plugin_cli.commands import publish_cmd
    from plugin.neko_plugin_cli.core import project

    if shutil.which("git") is None:
        pytest.skip("git is not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=plugin_dir, check=True)
    outer = tmp_path / "outer"
    subprocess.run(["git", "init", "-q", str(outer)], check=True)
    # The outer repository has the tag; the plugin's does not.
    for args in (
        ["-c", "user.name=CLI Test", "-c", "user.email=cli@example.com", "commit", "-q", "--allow-empty", "-m", "x"],
        ["tag", "v0.0.1"],
    ):
        subprocess.run(["git", *args], cwd=outer, check=True, capture_output=True)
    monkeypatch.setenv("GIT_DIR", str(outer / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(outer))
    # Configuration passed through the environment is not a repository
    # location: CI uses it for credentials and safe.directory, so it stays.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "neko.fromenv")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "kept")
    # Plain GIT_CONFIG redirects `git config` to another file: dropped.
    elsewhere = tmp_path / "elsewhere.gitconfig"
    elsewhere.write_text("[neko]\n\telsewhere = leaked\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG", str(elsewhere))

    assert publish_cmd._git_config_values(plugin_dir, "neko.fromenv") == ["kept"]
    assert publish_cmd._git_config_values(plugin_dir, "neko.elsewhere") == []
    assert Path(publish_cmd._git(plugin_dir, "rev-parse", "--show-toplevel")).resolve() == plugin_dir.resolve()
    init_cmd._run_git(["config", "neko.test", "init"], cwd=plugin_dir)
    project._run_git(["config", "neko.test2", "project"], cwd=plugin_dir)
    assert publish_cmd._git_config_values(plugin_dir, "neko.test") == ["init"]
    assert publish_cmd._local_tag_commit(plugin_dir, "v0.0.1") is None

    def config(repo: Path, key: str) -> str:
        completed = subprocess.run(
            ["git", "config", "--get", key],
            cwd=repo,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_CEILING_DIRECTORIES"},
            capture_output=True,
            text=True,
        )
        return completed.stdout.strip()

    assert config(plugin_dir, "neko.test2") == "project"
    assert config(outer, "neko.test") == ""
    assert config(outer, "neko.test2") == ""


def test_ignored_link_warning_skips_what_the_build_excludes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A venv in the plugin (ignored by the scaffolded .gitignore) holds links,
    # but the build never packages .venv/, so the warning must not count it;
    # the same for [tool.neko.build] excludes. A link the build would copy
    # still counts.
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plugin_dir = _init_committed(tmp_path, "build_excludes")
    with (plugin_dir / ".gitignore").open("a", encoding="utf-8") as gitignore:
        gitignore.write(".venv/\nscratch/\nlocal_cache/\n*.lnk\n")
    with (plugin_dir / "pyproject.toml").open("a", encoding="utf-8") as pyproject:
        pyproject.write('\n[tool.neko.build]\nexclude_dirs = ["scratch"]\nexclude = ["*.lnk"]\n')
    _commit_all(plugin_dir)
    target = tmp_path / "outside.txt"
    target.write_text("outside\n", encoding="utf-8")
    try:
        (plugin_dir / ".venv" / "bin").mkdir(parents=True)
        (plugin_dir / ".venv" / "bin" / "python").symlink_to(target)
        (plugin_dir / ".venv" / "lib64").symlink_to(plugin_dir / ".venv" / "bin", target_is_directory=True)
        (plugin_dir / "scratch").mkdir()
        (plugin_dir / "scratch" / "data").symlink_to(target)
        (plugin_dir / "notes.lnk").symlink_to(target)
        (plugin_dir / "local_cache").mkdir()
        (plugin_dir / "local_cache" / "config.txt").symlink_to(target)
        # The build does not follow a directory symlink (it makes an empty
        # directory), unlike a junction, so nothing of its target is copied.
        (plugin_dir / "local_cache" / "shared").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available here")

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 0
    captured = capsys.readouterr()
    assert "symbolic links" not in captured.err
    assert f"[WARNING] 1 symbolic link(s) in gitignored paths ({Path('local_cache/config.txt')})" in captured.out

    # Release also rejects the directory link, but keeps build exclusions.
    assert _release_check(plugin_dir, tmp_path / "target") == 1
    assert (
        "plugin source must not contain symbolic links: "
        f"{Path('local_cache/config.txt')}, {Path('local_cache/shared')}\n"
    ) in capsys.readouterr().err

    # Build-excluded ignored directories are not even walked by the link scan.
    from plugin.neko_plugin_cli.core.build_rules import load_build_rules
    from plugin.neko_plugin_cli.core.toml_utils import load_toml
    from plugin.neko_plugin_cli.repo_state import ignored_untracked_paths

    ignored_paths = ignored_untracked_paths(plugin_dir)
    rules = load_build_rules(load_toml(plugin_dir / "pyproject.toml"))
    real_scandir = os.scandir

    def scandir(path):
        assert Path(path) not in {plugin_dir / ".venv", plugin_dir / "scratch"}
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    issues = []
    validate_cmd._check_symlink_tree(plugin_dir, issues, ignored_paths=ignored_paths, build_rules=rules)
    assert [severity for severity, _ in issues] == ["warning"]


def test_link_scan_keeps_going_when_an_ignored_link_cannot_be_followed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # e.g. an ignored link into a directory the user cannot enter: is_dir()
    # raises. The scan must still reach and report the tracked link.
    plugin_dir = _plugin_with_ignored_links(tmp_path, monkeypatch, junction=False)
    ignored_link = plugin_dir / "node_modules" / ".pnpm" / "pkg"
    real_is_dir = Path.is_dir

    def is_dir(self):
        if self == ignored_link:
            raise PermissionError(13, "Permission denied", str(self))
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", is_dir)

    assert neko_plugin_cli.main(["check", str(plugin_dir)]) == 1
    captured = capsys.readouterr()
    assert f"plugin source must not contain symbolic links: {Path('assets/pkg')}\n" in captured.err
    assert "could not be scanned" not in captured.out
    assert f"[WARNING] 1 symbolic link(s) in gitignored paths ({Path('node_modules/.pnpm/pkg')})" in captured.out

    # The build fails on the same is_dir() call, so file-only rules that
    # would drop a file link do not hide it from the warning.
    from plugin.neko_plugin_cli.core.build_rules import BuildRuleSet

    issues = []
    validate_cmd._check_symlink_tree(
        plugin_dir,
        issues,
        ignored_paths=["node_modules/"],
        build_rules=BuildRuleSet(exclude=["node_modules/.pnpm/pkg"]),
    )
    assert any("1 symbolic link(s) in gitignored paths" in message for _, message in issues)


def test_validate_plugin_dir_supports_plugin_service_and_service_panel(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path, "service_cli_demo")
    manifest = plugin_dir / "plugin.toml"
    base_toml = manifest.read_text(encoding="utf-8")

    # 1. Valid [plugin.service] + panel mode="service" (strict validates listen declaration)
    manifest.write_text(
        base_toml
        + '\n[permissions.require]\n"system.network:listen" = { reason = "Local web service" }\n'
        + '\n[plugin.service]\nenabled = true\nwebsocket = true\n'
        + '\n[[plugin.ui.panel]]\nid = "main"\nmode = "service"\nentry = "/app"\n',
        encoding="utf-8",
    )
    issues_ok = validate_plugin_dir(plugin_dir)
    assert not [msg for level, msg in issues_ok if level == "error"], issues_ok

    # 2. panel mode="service" without [plugin.service].enabled = true fails validation.
    manifest.write_text(
        base_toml
        + '\n[[plugin.ui.panel]]\nid = "main"\nmode = "service"\n',
        encoding="utf-8",
    )
    issues_missing = validate_plugin_dir(plugin_dir)
    assert any(level == "error" and "service" in msg.lower() for level, msg in issues_missing)

    # 3. Traversal entry on service panel fails validation.
    manifest.write_text(
        base_toml
        + '\n[plugin.service]\nenabled = true\n'
        + '\n[[plugin.ui.panel]]\nid = "main"\nmode = "service"\nentry = "../bad"\n',
        encoding="utf-8",
    )
    issues_bad_entry = validate_plugin_dir(plugin_dir)
    assert any(level == "error" for level, _msg in issues_bad_entry)

    # 4. [plugin.service] enabled = false (including boolean string false) rejects service panel.
    manifest.write_text(
        base_toml
        + '\n[plugin.service]\nenabled = "false"\n'
        + '\n[[plugin.ui.panel]]\nid = "main"\nmode = "service"\n',
        encoding="utf-8",
    )
    issues_disabled = validate_plugin_dir(plugin_dir)
    assert any(level == "error" and "service" in msg.lower() for level, msg in issues_disabled)

    # 5. mode="service" paired with external url or used on guide fails validation.
    manifest.write_text(
        base_toml
        + '\n[permissions.require]\n"system.network:listen" = { reason = "Local web service" }\n'
        + '\n[plugin.service]\nenabled = true\n'
        + '\n[[plugin.ui.panel]]\nid = "main"\nmode = "service"\nurl = "https://example.com"\n'
        + '\n[plugin.ui.guide]\nmode = "service"\nentry = "/guide"\n',
        encoding="utf-8",
    )
    issues_mode_rules = validate_plugin_dir(plugin_dir)
    errors_mode_rules = [msg for level, msg in issues_mode_rules if level == "error"]
    assert any("url" in msg.lower() for msg in errors_mode_rules)
    assert any("guide" in msg.lower() or "panel" in msg.lower() for msg in errors_mode_rules)


def test_validate_plugin_dir_accepts_can_freeze_lifecycle_and_lazy_runtime_fields(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    init_py = plugin_dir / "__init__.py"
    init_py.write_text(
        init_py.read_text(encoding="utf-8")
        + "\nfrom plugin.sdk import lifecycle\n\n"
        + "@lifecycle(id=\"can_freeze\")\n"
        + "async def _can_freeze():\n"
        + "    return {\"allow\": True}\n",
        encoding="utf-8",
    )
    manifest = plugin_dir / "plugin.toml"
    base_toml = manifest.read_text(encoding="utf-8")
    runtime_header = "[plugin_runtime]\n"
    assert runtime_header in base_toml
    manifest.write_text(
        base_toml.replace(
            runtime_header,
            runtime_header + 'activation = "on_demand"\nidle_freeze_seconds = 300\n',
            1,
        ),
        encoding="utf-8",
    )
    issues = validate_plugin_dir(plugin_dir)
    assert not [msg for level, msg in issues if level == "error"], issues
    assert not [
        msg for _level, msg in issues
        if "activation" in msg or "idle_freeze_seconds" in msg or "can_freeze" in msg
    ], issues

    # Invalid runtime lazy fields still fail validation cleanly.
    manifest.write_text(
        base_toml.replace(
            runtime_header,
            runtime_header + 'activation = "bogus"\nidle_freeze_seconds = 5\n',
            1,
        ),
        encoding="utf-8",
    )
    bad_issues = validate_plugin_dir(plugin_dir)
    bad_errors = [msg for level, msg in bad_issues if level == "error"]
    assert any("[plugin_runtime].activation" in msg for msg in bad_errors), bad_errors
    assert any("[plugin_runtime].idle_freeze_seconds" in msg for msg in bad_errors), bad_errors


def test_validate_plugin_dir_supports_isolation_in_plugin_and_runtime_tables(
    tmp_path: Path,
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    manifest = plugin_dir / "plugin.toml"
    base_toml = manifest.read_text(encoding="utf-8")
    plugin_header = "[plugin]\n"
    runtime_header = "[plugin_runtime]\n"
    assert plugin_header in base_toml
    assert runtime_header in base_toml

    valid_toml = base_toml.replace(
        plugin_header,
        plugin_header + 'isolation = "dedicated"\n',
        1,
    ).replace(
        runtime_header,
        runtime_header + 'isolation = "AUTO"\n',
        1,
    )
    manifest.write_text(valid_toml, encoding="utf-8")
    issues = validate_plugin_dir(plugin_dir)
    assert not [msg for level, msg in issues if level == "error"], issues
    assert not [msg for _level, msg in issues if "isolation" in msg], issues

    for bad_plugin_iso, bad_runtime_iso in [('"bogus"', '"bogus"'), ("true", "123")]:
        bad_toml = base_toml.replace(
            plugin_header,
            plugin_header + f"isolation = {bad_plugin_iso}\n",
            1,
        ).replace(
            runtime_header,
            runtime_header + f"isolation = {bad_runtime_iso}\n",
            1,
        )
        manifest.write_text(bad_toml, encoding="utf-8")
        bad_issues = validate_plugin_dir(plugin_dir)
        bad_errors = [msg for level, msg in bad_issues if level == "error"]
        assert any("[plugin].isolation" in msg for msg in bad_errors), bad_errors
        assert any("[plugin_runtime].isolation" in msg for msg in bad_errors), bad_errors

@pytest.mark.parametrize("table, complaint", [
    ('default_action = "entry"\nentry_id = "hello"\nmotif = "cat-bell"\n', None),
    ('default_action = "entry"\n', "toolbar.entry_id is required"),
    ('default_action = "anything"\n', "[plugin.toolbar].default_action"),
    ('colour = "red"\n', "[plugin.toolbar].colour"),
])
def test_check_knows_the_toolbar_table_and_says_what_the_host_would_drop(tmp_path: Path, table, complaint) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    manifest = plugin_dir / "plugin.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + f"\n[plugin.toolbar]\n{table}", encoding="utf-8",
    )
    said = [(level, msg) for level, msg in validate_plugin_dir(plugin_dir) if "toolbar" in msg]
    assert [level for level, _msg in said] == ([] if complaint is None else ["error"])
    assert complaint is None or complaint in said[0][1]


@pytest.mark.parametrize("decorator, refused", [
    ('@plugin_entry(id="late")', True),
    ('@llm_tool(name="late")', True),
    ('@lifecycle(id="startup")', True),
    ('@lifecycle(id="unfreeze")', True),
    # These two may be plain functions.
    ('@lifecycle(id="shutdown")', False),
    ('@lifecycle(id="can_freeze")', False),
    # What a decorator of the plugin's own returns cannot be told from the source.
    ('@plugin_entry(id="late")\n@make_async', False),
])
def test_check_reports_a_handler_the_host_refuses_to_run(tmp_path: Path, decorator, refused) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    source = plugin_dir / "__init__.py"
    before = source.read_text(encoding="utf-8")
    for word, expected in (("def", refused), ("async def", False)):
        source.write_text(
            before + "\nfrom plugin.sdk.plugin import lifecycle, llm_tool, plugin_entry\n\n"
            f"{decorator}\n{word} late(self):\n    return None\n",
            encoding="utf-8",
        )
        said = [level for level, msg in validate_plugin_dir(plugin_dir) if "must decorate an async def" in msg]
        assert said == (["error"] if expected else []), word


@pytest.mark.parametrize("timeout, refused", [(300, False), (300.5, True)])
def test_check_reports_a_tool_timeout_main_server_refuses(tmp_path: Path, timeout, refused) -> None:
    from main_routers.tool_router import ToolRegisterRequest
    from pydantic import ValidationError

    plugin_dir = _make_plugin_dir(tmp_path)
    source = plugin_dir / "__init__.py"
    source.write_text(
        source.read_text(encoding="utf-8") + "\nfrom plugin.sdk.plugin import llm_tool\n\n"
        f'@llm_tool(name="slow", timeout={timeout})\nasync def slow(self):\n    return None\n',
        encoding="utf-8",
    )
    said = [level for level, msg in validate_plugin_dir(plugin_dir) if "@llm_tool timeout" in msg]
    assert said == (["error"] if refused else [])
    # The bound is main_server's.
    request = {"name": "slow", "callback_url": "http://127.0.0.1/x", "timeout_seconds": timeout}
    if refused:
        with pytest.raises(ValidationError):
            ToolRegisterRequest(**request)
    else:
        ToolRegisterRequest(**request)


def test_market_check_reads_origin_of_a_plugin_in_the_builtin_root(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """init puts the plugin, with a repository of its own, where git checks are skipped."""
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    for name in ("GITHUB_REPOSITORY", "GITHUB_REF_NAME", "GITHUB_REF_TYPE"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "neko"
    monkeypatch.setattr(neko_plugin_cli, "resolve_default_paths", lambda: CliDefaults(
        root / "plugin", root / "target", root / "plugin/plugins", root / "profiles",
    ))
    plugin_dir = root / "plugin" / "plugins" / "builtin_demo"
    assert neko_plugin_cli.main(["init", "builtin_demo", "--output", str(plugin_dir)]) == 0
    check = ["check", "-r", "--market-release", "--skip-tests", "builtin_demo"]
    capsys.readouterr()

    assert neko_plugin_cli.main(check) == 1
    err = capsys.readouterr().err
    assert "git remote 'origin' is not configured for market release" in err
    assert "[ERROR] git working tree has uncommitted or untracked files" in err
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/alice/n.e.k.o_plugin_builtin_demo.git"],
        cwd=plugin_dir, check=True, capture_output=True,
    )
    _commit_all(plugin_dir)
    # The opt-in scan reads that repository as well, not only the package.
    monkeypatch.setenv("NEKO_PLUGIN_MARKET_SECURITY_CHECKS", "1")
    capsys.readouterr()
    assert neko_plugin_cli.main(check) == 0
    out = capsys.readouterr().out
    assert "market_check_mode=source-security" in out
    assert "git checks are skipped" not in out

    # The Market builds the pushed commit, this command packs the working tree.
    (plugin_dir / "extra.py").write_text("", encoding="utf-8")
    assert neko_plugin_cli.main(check) == 1
    assert "[ERROR] git working tree has uncommitted or untracked files: extra.py" in capsys.readouterr().err
    # Without the option it may be the copy Market CI mounts there.
    assert neko_plugin_cli.main([arg for arg in check if arg != "--market-release"]) == 0
