"""Project-local dependency editing, inspection and clean synchronization."""
from __future__ import annotations

import subprocess
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from plugin.neko_plugin_cli.core import vendor_sync
from plugin.neko_plugin_cli.core.python_packages import (
    PythonPackagesError,
    check_python_packages,
    inspect_python_packages,
    save_python_requirements,
)
from plugin.neko_plugin_cli.core.toml_utils import tomllib


def _project(tmp_path: Path, text: str) -> Path:
    project = tmp_path / "example"
    project.mkdir()
    (project / "pyproject.toml").write_text(text, encoding="utf-8")
    return project


def _distribution(project: Path, name: str, version: str, *headers: str) -> None:
    info = project / "vendor" / f"{name}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "\n".join(headers) + "\n",
        encoding="utf-8",
    )


def test_inventory_never_uses_host_distributions(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["packaging", "N.E.K.O", "demo; python_version < \'2\'"]\n')
    snapshot = inspect_python_packages(project)
    assert [row["status"] for row in snapshot["requirements"]] == ["missing", "host_provided", "not_applicable"]
    assert snapshot["installed"] == []


def test_inventory_reports_versions_and_direct_relationship(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["demo>=2"]\n')
    _distribution(project, "demo", "1.0", "Summary: Demonstration", "Requires-Dist: helper>=1")
    _distribution(project, "helper", "1.5")
    snapshot = inspect_python_packages(project)
    assert snapshot["requirements"][0]["status"] == "version_mismatch"
    assert snapshot["installed"][0]["direct"] is True
    assert snapshot["installed"][0]["requires_dist"] == ["helper>=1"]
    assert snapshot["installed"][1]["direct"] is False


def test_prerelease_requirement_status_agrees_with_runtime_check(tmp_path):
    from plugin.core.python_dependencies import find_missing_python_requirements

    project = _project(tmp_path, '[project]\ndependencies = ["demo>=1"]\n')
    _distribution(project, "demo", "2.0rc1")
    assert inspect_python_packages(project)["requirements"][0]["status"] == "version_mismatch"
    assert find_missing_python_requirements(["demo>=1"], search_paths=[project / "vendor"]) == ["demo>=1"]


def test_closure_tracks_extras_cycles_and_platform_markers(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["demo[socks]"]\n')
    _distribution(project, "demo", "1.0", 'Requires-Dist: helper>=2; extra == "socks"',
                  'Requires-Dist: inactive; python_version < "2"',
                  'Requires-Dist: optional; extra == "other"')
    _distribution(project, "helper", "1.0", "Requires-Dist: demo[socks]")
    snapshot = check_python_packages(project)
    assert [(row["code"], row["package"]) for row in snapshot["issues"]] == [("dependency_version_mismatch", "demo")]


def test_closure_reports_missing_transitive_dependency_and_python_constraint(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["demo"]\n')
    _distribution(project, "demo", "1.0", "Requires-Dist: missing", "Requires-Python: <2")
    codes = {row["code"] for row in check_python_packages(project)["issues"]}
    assert codes == {"dependency_missing", "python_version_mismatch"}


def test_check_separates_its_findings_from_inspection_diagnostics(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["demo", "absent"]\n')
    _distribution(project, "demo", "1.0", "Requires-Dist: missing")
    snapshot = check_python_packages(project)
    inspected = inspect_python_packages(project)["issues"]
    # issues = the inspection's diagnostics, then the check's own findings.
    assert [row["code"] for row in inspected] == ["missing"]
    assert snapshot["issues"] == inspected + snapshot["check_issues"]
    assert [row["code"] for row in snapshot["check_issues"]] == ["dependency_missing"]


def test_graph_preserves_shared_dependencies_and_unrelated_installed_packages(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["alpha", "beta"]\n')
    _distribution(project, "alpha", "1.0", "Requires-Dist: shared>=1")
    _distribution(project, "beta", "1.0", "Requires-Dist: shared>=1")
    _distribution(project, "shared", "1.5")
    _distribution(project, "standalone", "1.0", "Requires-Dist: helper")
    _distribution(project, "helper", "1.0")
    graph = inspect_python_packages(project)["dependency_graph"]
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert graph["roots"] == ["alpha", "beta"]
    assert graph["other_roots"] == ["standalone"]
    assert nodes["shared"]["required_by"] == ["alpha", "beta"]
    assert nodes["alpha"]["dependencies"] == [{"id": "shared", "requirements": ["shared>=1"], "status": "satisfied"}]


def test_graph_uses_active_extras_markers_and_missing_nodes(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["demo[socks]", "skipped; python_version < \'2\'"]\n')
    _distribution(project, "demo", "1.0", 'Requires-Dist: socks_lib>=2; extra == "socks"',
                  'Requires-Dist: inactive; python_version < "2"', 'Requires-Dist: unselected; extra == "other"')
    graph = inspect_python_packages(project)["dependency_graph"]
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert graph["roots"] == ["demo"]
    assert set(nodes) == {"demo", "socks-lib"}
    assert nodes["socks-lib"]["version"] is None
    assert nodes["socks-lib"]["status"] == "missing"
    assert nodes["socks-lib"]["required_by"] == ["demo"]


def test_graph_keeps_a_disconnected_cycle_reachable_without_recursive_data(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    _distribution(project, "alpha", "1.0", "Requires-Dist: beta")
    _distribution(project, "beta", "1.0", "Requires-Dist: alpha")
    graph = inspect_python_packages(project)["dependency_graph"]
    assert graph["roots"] == []
    assert graph["other_roots"] == ["alpha"]
    assert len(graph["nodes"]) == 2
    assert {node["id"]: node["required_by"] for node in graph["nodes"]} == {"alpha": ["beta"], "beta": ["alpha"]}


def test_graph_reports_requirement_conflicts_on_the_installed_node(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["alpha>=2", "beta"]\n')
    _distribution(project, "alpha", "1.0", "Requires-Dist: child>=2")
    _distribution(project, "beta", "1.0", "Requires-Dist: child<2")
    _distribution(project, "child", "1.0")
    graph = inspect_python_packages(project)["dependency_graph"]
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert nodes["alpha"]["declarations"] == ["alpha>=2"]
    assert nodes["alpha"]["status"] == "version_mismatch"
    assert nodes["child"]["status"] == "version_mismatch"
    assert nodes["child"]["required_by"] == ["alpha", "beta"]


def test_graph_reports_invalid_distribution_names_without_breaking_inventory(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    _distribution(project, "not a package name", "1.0")
    snapshot = inspect_python_packages(project)
    assert snapshot["dependency_graph"]["nodes"] == []
    assert snapshot["issues"][0]["code"] == "invalid_metadata"


def test_save_preserves_comments_and_other_tables(tmp_path):
    original = '''# User configuration
[project] # Keep this comment
name = 'example'
dependencies = [
    "old", # Needed for old functionality
    # Keep this explanation
]

[tool.example]
message = "do not reformat this"
'''
    project = _project(tmp_path, original)
    snapshot = inspect_python_packages(project)
    saved = save_python_requirements(project, ["new>=2"], snapshot["revision"])
    text = (project / "pyproject.toml").read_text()
    assert text.startswith("# User configuration\n[project] # Keep this comment\nname = 'example'\n")
    assert "# Needed for old functionality" in text
    assert "# Keep this explanation" in text
    assert text.endswith('[tool.example]\nmessage = "do not reformat this"\n')
    assert tomllib.loads(text)["project"]["dependencies"] == ["new>=2"]
    assert saved["revision"] != snapshot["revision"]


@pytest.mark.parametrize("text", ["", "# Empty project\n", "[project]", '[project]\nname="example"\n[tool.test]\nvalue=1\n'])
def test_save_adds_missing_dependencies_without_losing_configuration(tmp_path, text):
    project = _project(tmp_path, text)
    snapshot = inspect_python_packages(project)
    save_python_requirements(project, ["demo"], snapshot["revision"])
    parsed = tomllib.loads((project / "pyproject.toml").read_text())
    assert parsed["project"]["dependencies"] == ["demo"]
    if "tool.test" in text:
        assert parsed["tool"]["test"]["value"] == 1


def test_save_rejects_external_editor_conflict(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["old"]\n')
    snapshot = inspect_python_packages(project)
    changed = '[project]\ndependencies = ["editor-change"]\n'
    (project / "pyproject.toml").write_text(changed)
    with pytest.raises(PythonPackagesError, match="changed") as error:
        save_python_requirements(project, ["new"], snapshot["revision"])
    assert error.value.code == "PYTHON_PACKAGES_REVISION_CONFLICT"
    assert (project / "pyproject.toml").read_text() == changed


def test_save_preserves_existing_urls_but_rejects_new_source_edits(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["demo @ https://example.invalid/demo.whl"]\n')
    snapshot = inspect_python_packages(project)
    assert snapshot["requirements"][0]["editable"] is False
    snapshot = save_python_requirements(project, [snapshot["requirements"][0]["requirement"], "other"], snapshot["revision"])
    with pytest.raises(PythonPackagesError) as error:
        save_python_requirements(project, ["new @ https://example.invalid/new.whl"], snapshot["revision"])
    assert error.value.code == "PYTHON_PACKAGES_REQUIREMENT_SOURCE_UNSUPPORTED"


def test_save_refuses_inline_project_instead_of_reformatting_it(tmp_path):
    text = 'project = {dependencies = ["old"], name = "example"}\n'
    project = _project(tmp_path, text)
    with pytest.raises(PythonPackagesError) as error:
        save_python_requirements(project, ["new"], inspect_python_packages(project)["revision"])
    assert error.value.code == "PYTHON_PACKAGES_FORMAT_UNSUPPORTED"
    assert (project / "pyproject.toml").read_text() == text


def test_save_refuses_dotted_top_level_project_dependencies_without_reformatting(tmp_path):
    text = 'project.name = "example"\nproject.dependencies = ["old"]\n'
    project = _project(tmp_path, text)
    with pytest.raises(PythonPackagesError) as error:
        save_python_requirements(project, ["new"], inspect_python_packages(project)["revision"])
    assert error.value.code == "PYTHON_PACKAGES_FORMAT_UNSUPPORTED"
    assert (project / "pyproject.toml").read_text() == text


def test_save_handles_multiline_strings_with_bracket_lines_and_fake_headers(tmp_path):
    original = '''[tool.notes]
example = """
[project]
dependencies = ["fake"]
"""

[project]
name = "example"
description = """
Usage notes:
[optional] bracketed line inside description
dependencies = ["also-fake"]
"""
keywords = [
    "alpha",
]
dependencies = ["old"]

[tool.after]
keep = true
'''
    project = _project(tmp_path, original)
    snapshot = inspect_python_packages(project)
    save_python_requirements(project, ["new>=2.0"], snapshot["revision"])
    updated = (project / "pyproject.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(updated)
    assert parsed["project"]["dependencies"] == ["new>=2.0"]
    assert "[optional] bracketed line inside description" in parsed["project"]["description"]
    assert 'dependencies = ["fake"]' in parsed["tool"]["notes"]["example"]
    assert parsed["tool"]["after"]["keep"] is True


def test_clean_with_last_dependency_removed_empties_vendor_without_installer(tmp_path, monkeypatch):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    _distribution(project, "old", "1.0")
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(vendor_sync, "_lock_dir", lambda: locks)

    def no_installer(*args, **kwargs):
        pytest.fail("An empty dependency set must not invoke an installer")

    assert vendor_sync.sync_vendor(project, clean=True, installer_runner=no_installer) == 0
    assert list((project / "vendor").iterdir()) == []


def test_injected_installer_uses_staging_and_failure_preserves_existing_vendor(tmp_path, monkeypatch):
    project = _project(tmp_path, '[project]\ndependencies = ["new"]\n')
    _distribution(project, "old", "1.0")
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(vendor_sync, "_lock_dir", lambda: locks)
    commands = []

    def failed(command, *, label):
        commands.append(command)
        return subprocess.CompletedProcess(command, 1, stdout="resolver failed")

    assert vendor_sync.sync_vendor(project, clean=True, installer_runner=failed, uv_executable="managed-uv") == 1
    assert commands[0][0] == "managed-uv"
    assert ".vendor.staging-" in commands[0][commands[0].index("--target") + 1]
    assert inspect_python_packages(project)["installed"][0]["name"] == "old"


def test_save_and_sync_use_same_project_lock(tmp_path, monkeypatch):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(vendor_sync, "_lock_dir", lambda: locks)
    revision = inspect_python_packages(project)["revision"]
    with vendor_sync.dependency_lock(project):
        with pytest.raises(PythonPackagesError) as error:
            save_python_requirements(project, ["demo"], revision)
    assert error.value.code == "PYTHON_PACKAGES_BUSY"


def test_task_cancelled_after_installer_keeps_old_vendor(tmp_path, monkeypatch):
    project = _project(tmp_path, '[project]\ndependencies = ["new"]\n')
    _distribution(project, "old", "1.0")
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(vendor_sync, "_lock_dir", lambda: locks)
    cancel = False
    phases = []

    class Cancelled(Exception):
        pass

    def run(command, *, label):
        nonlocal cancel
        cancel = True
        return subprocess.CompletedProcess(command, 0, stdout="completed")

    def checkpoint():
        if cancel:
            raise Cancelled

    with pytest.raises(Cancelled):
        vendor_sync.sync_vendor(project, installer_runner=run, uv_executable="uv",
                                progress=phases.append, check_cancelled=checkpoint)
    assert phases == ["preparing", "installing"]
    assert inspect_python_packages(project)["installed"][0]["name"] == "old"
    assert not list(project.glob(".vendor.staging-*"))


def test_task_report_receives_lock_failure_without_global_output_redirection(tmp_path, monkeypatch):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(vendor_sync, "_lock_dir", lambda: locks)
    messages = []
    with vendor_sync.dependency_lock(project):
        assert vendor_sync.sync_vendor(project, report=messages.append) == 1
    assert len(messages) == 1
    assert "already in progress" in messages[0]


@pytest.mark.parametrize("requirement", [
    'demo; python_version ~= "not-a-version"', 'demo; "feature" in dependency_groups',
])
def test_save_rejects_marker_evaluation_errors_before_writing(tmp_path, requirement):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    original = (project / "pyproject.toml").read_bytes()
    with pytest.raises(PythonPackagesError) as error:
        save_python_requirements(project, [requirement],
                                 inspect_python_packages(project)["revision"])
    assert error.value.code == "PYTHON_PACKAGES_REQUIREMENTS_INVALID"
    assert (project / "pyproject.toml").read_bytes() == original


@pytest.mark.parametrize("invalid", [
    'broken; python_version ~= "not-a-version"', 'broken; "feature" in dependency_groups',
])
def test_inventory_reports_marker_evaluation_errors_and_keeps_valid_packages(tmp_path, invalid):
    project = _project(tmp_path, '[project]\ndependencies = ' + json.dumps([invalid, "demo"]) + '\n')
    _distribution(project, "demo", "1.0", f"Requires-Dist: {invalid}")
    snapshot = check_python_packages(project)
    assert snapshot["requirements"][0]["status"] == "invalid_metadata"
    assert snapshot["requirements"][1]["status"] == "satisfied"
    assert {issue["code"] for issue in snapshot["issues"]} == {"invalid_requirement", "invalid_metadata"}
    assert [node["id"] for node in snapshot["dependency_graph"]["nodes"]] == ["demo"]


def test_checks_include_manually_installed_packages_outside_declared_closure(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["demo"]\n')
    _distribution(project, "demo", "1.0")
    _distribution(project, "manual", "1.0", "Requires-Dist: missing", "Requires-Python: <2")
    snapshot = check_python_packages(project)
    assert snapshot["dependency_graph"]["other_roots"] == ["manual"]
    assert {(issue["code"], issue["package"]) for issue in snapshot["issues"]} == {
        ("dependency_missing", "manual"), ("python_version_mismatch", "manual"),
    }


def test_save_refuses_to_replace_a_symlinked_pyproject(tmp_path):
    project = _project(tmp_path, '[project]\ndependencies = ["old"]\n')
    path = project / "pyproject.toml"
    shared = tmp_path / "shared.toml"
    path.replace(shared)
    try:
        path.symlink_to(shared)
    except OSError:
        pytest.skip("symlink creation requires OS permission")
    with pytest.raises(PythonPackagesError) as error:
        save_python_requirements(project, ["new"], inspect_python_packages(project)["revision"])
    assert error.value.code == "PYTHON_PACKAGES_FORMAT_UNSUPPORTED"
    assert path.is_symlink()
    assert tomllib.loads(shared.read_text())["project"]["dependencies"] == ["old"]


def test_save_refuses_a_project_replaced_while_acquiring_its_lock(tmp_path, monkeypatch):
    project = _project(tmp_path, '[project]\ndependencies = ["old"]\n')
    revision = inspect_python_packages(project)["revision"]
    moved = tmp_path / "moved"
    real_lock = vendor_sync.portalocker.Lock

    def lock(*args, **kwargs):
        project.rename(moved)
        project.mkdir()
        (project / "pyproject.toml").write_bytes((moved / "pyproject.toml").read_bytes())
        return real_lock(*args, **kwargs)

    monkeypatch.setattr(vendor_sync.portalocker, "Lock", lock)
    with pytest.raises(PythonPackagesError) as error:
        save_python_requirements(project, ["new"], revision)
    assert error.value.code == "PYTHON_PACKAGES_REVISION_CONFLICT"
    assert tomllib.loads((project / "pyproject.toml").read_text())["project"]["dependencies"] == ["old"]


def test_save_rechecks_external_editor_changes_after_staging(tmp_path, monkeypatch):
    from plugin.neko_plugin_cli.core import python_packages

    project = _project(tmp_path, '[project]\ndependencies = ["old"]\n')
    revision = inspect_python_packages(project)["revision"]
    path = project / "pyproject.toml"
    changed = '[project]\ndependencies = ["editor-change"]\n'
    real_fsync = python_packages.os.fsync

    def fsync(descriptor):
        real_fsync(descriptor)
        path.write_text(changed, encoding="utf-8")

    monkeypatch.setattr(python_packages.os, "fsync", fsync)
    with pytest.raises(PythonPackagesError) as error:
        save_python_requirements(project, ["new"], revision)
    assert error.value.code == "PYTHON_PACKAGES_REVISION_CONFLICT"
    assert path.read_text() == changed
    assert not list(project.glob(".python-packages-*"))


@pytest.mark.parametrize("declarations", [
    ["demo_lib>=1", "Demo-Lib>=1"],
    ["demo[extra_feature]>=1", "Demo[EXTRA.Feature]>=1"],
    ["demo_lib[b,a]>=1,<3", "Demo-Lib[a,b] <3,>=1"],
])
def test_save_rejects_normalized_duplicate_distribution_names_and_extras(tmp_path, declarations):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    original = (project / "pyproject.toml").read_bytes()
    with pytest.raises(PythonPackagesError) as error:
        save_python_requirements(project, declarations, inspect_python_packages(project)["revision"])
    assert error.value.code == "PYTHON_PACKAGES_REQUIREMENTS_DUPLICATE"
    assert (project / "pyproject.toml").read_bytes() == original


@pytest.mark.parametrize("declarations", [
    ["demo_lib>=1", "Demo-Lib<3"],
    ['demo; python_version < "3.11"', 'Demo; python_version >= "3.11"'],
    ["demo[feature_one]", "Demo[feature_two]"],
])
def test_save_preserves_distinct_specifiers_markers_and_extras(tmp_path, declarations):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    saved = save_python_requirements(project, declarations, inspect_python_packages(project)["revision"])
    assert [row["requirement"] for row in saved["requirements"]] == declarations


@pytest.mark.parametrize("dynamic", ["false", '"dependencies"', "[false]", "{}"])
def test_inspection_reports_invalid_dynamic_field_as_a_project_error(tmp_path, dynamic):
    project = _project(tmp_path, '[project]\ndynamic = ' + dynamic + '\ndependencies = []\n')
    with pytest.raises(PythonPackagesError) as error:
        inspect_python_packages(project)
    assert error.value.code == "PYTHON_PACKAGES_PROJECT_INVALID"


@pytest.mark.parametrize("invalid", ["legacy ???", 'legacy; python_version ~= "not-a-version"'])
def test_save_requires_valid_target_declarations_and_can_remove_invalid_ones(tmp_path, invalid):
    project = _project(tmp_path, '[project]\ndependencies = ' + json.dumps([invalid]) + '\n')
    path = project / "pyproject.toml"
    original = path.read_bytes()
    revision = inspect_python_packages(project)["revision"]
    with pytest.raises(PythonPackagesError) as error:
        save_python_requirements(project, [invalid, "new-package"], revision)
    assert error.value.code == "PYTHON_PACKAGES_REQUIREMENTS_INVALID"
    assert path.read_bytes() == original
    saved = save_python_requirements(project, ["new-package"], revision)
    assert [row["requirement"] for row in saved["requirements"]] == ["new-package"]


@pytest.mark.parametrize("kind", ["directory", "fifo", "device-link"])
@pytest.mark.parametrize("operation", ["inspect", "sync"])
def test_non_regular_pyproject_has_a_clear_error_without_reading_it(tmp_path, monkeypatch, kind, operation):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    path = project / "pyproject.toml"
    path.unlink()
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("named pipes require POSIX")
        os.mkfifo(path)
    else:
        if os.name == "nt":
            pytest.skip("device-file symlink requires POSIX")
        path.symlink_to(os.devnull)
    real_read_bytes = Path.read_bytes

    def read_bytes(candidate):
        if candidate == path:
            pytest.fail("non-regular pyproject must not be opened (a FIFO would block)")
        return real_read_bytes(candidate)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    vendor = project / "vendor"
    vendor.mkdir()
    (vendor / "manual.py").write_text("manual")
    if operation == "inspect":
        with pytest.raises(PythonPackagesError, match="must be a regular file") as error:
            inspect_python_packages(project)
        assert error.value.code == "PYTHON_PACKAGES_PROJECT_INVALID"
    else:
        locks = tmp_path / "locks"
        locks.mkdir()
        monkeypatch.setattr(vendor_sync, "_lock_dir", lambda: locks)
        messages = []
        assert vendor_sync.sync_vendor(project, report=messages.append) == 1
        assert any("must be a regular file" in line for line in messages)
    assert (vendor / "manual.py").read_text() == "manual"


def test_regular_file_pyproject_symlink_keeps_inspection_and_sync_revisions_consistent(tmp_path, monkeypatch):
    project = _project(tmp_path, '[project]\ndependencies = []\n')
    path = project / "pyproject.toml"
    shared = tmp_path / "shared.toml"
    path.replace(shared)
    try:
        path.symlink_to(shared)
    except OSError:
        pytest.skip("symlink creation requires OS permission")
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(vendor_sync, "_lock_dir", lambda: locks)
    revision = inspect_python_packages(project)["revision"]
    assert revision == vendor_sync.pyproject_revision(shared.read_bytes())
    assert vendor_sync.sync_vendor(project, expected_revision=revision, clean=False) == 0
    assert path.is_symlink()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_save_creates_a_new_pyproject_with_the_umask_mode(tmp_path):
    project = tmp_path / "new_project"
    project.mkdir()
    snapshot = inspect_python_packages(project)
    previous = os.umask(0o022)
    try:
        save_python_requirements(project, ["demo"], snapshot["revision"])
    finally:
        os.umask(previous)
    assert stat.S_IMODE((project / "pyproject.toml").stat().st_mode) == 0o644
    assert not list(project.glob(".python-packages-*"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_save_keeps_the_mode_of_an_existing_pyproject(tmp_path, monkeypatch, mode):
    # The staged copy is owner-only while written: a private original may hold
    # index credentials, and a crash before its mode is copied leaves the copy.
    project = _project(tmp_path, '[project]\nname="example"\n')
    (project / "pyproject.toml").chmod(mode)
    snapshot = inspect_python_packages(project)
    staged_modes = []
    fsync = os.fsync

    def checking_fsync(descriptor):
        staged_modes.extend(stat.S_IMODE(item.stat().st_mode) for item in project.glob(".python-packages-*"))
        fsync(descriptor)

    monkeypatch.setattr(os, "fsync", checking_fsync)
    previous = os.umask(0o022)
    try:
        save_python_requirements(project, ["demo"], snapshot["revision"])
    finally:
        os.umask(previous)
    assert staged_modes == [0o600]
    assert stat.S_IMODE((project / "pyproject.toml").stat().st_mode) == mode
