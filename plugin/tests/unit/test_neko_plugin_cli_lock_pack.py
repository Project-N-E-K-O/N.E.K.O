"""`neko-plugin build` of a plugin with a uv.lock: packed without vendor/, after checks (no real uv)."""

from __future__ import annotations

from pathlib import Path
import subprocess
import zipfile

import pytest

from plugin.neko_plugin_cli.core import build as build_module
from plugin.neko_plugin_cli.core import lock_pack_checks as checks
from plugin.neko_plugin_cli.core.build import build_plugin

pytestmark = pytest.mark.plugin_unit

PY311 = (3, 11, 9)
_PURE = '{ url = "https://files.example/demo-1.0-py3-none-any.whl", hash = "sha256:00", size = 10 }'


def _lock(*packages: str, requires_python: str = ">=3.10", root_deps: str | None = None) -> str:
    names = [line.split('"')[1] for line in packages if line.startswith('name = "')]
    deps = root_deps if root_deps is not None else ", ".join(f'{{ name = "{name}" }}' for name in names)
    project = f'[[package]]\nname = "demo"\nversion = "0.1.0"\nsource = {{ virtual = "." }}\ndependencies = [{deps}]\n'
    body = "\n".join(f"[[package]]\n{package}" for package in packages)
    return f'version = 1\nrequires-python = "{requires_python}"\n\n{project}\n{body}\n'


def _registry(name: str, *wheels: str, registry: str = "https://pypi.org/simple", sdist: bool = True) -> str:
    lines = [f'name = "{name}"', 'version = "1.0"', f'source = {{ registry = "{registry}" }}']
    if sdist:
        lines.append(f'sdist = {{ url = "https://files.example/{name}-1.0.tar.gz", hash = "sha256:00", size = 1 }}')
    if wheels:
        rendered = ", ".join(
            f'{{ url = "https://files.example/{wheel}", hash = "sha256:00", size = 10 }}' for wheel in wheels
        )
        lines.append(f"wheels = [{rendered}]")
    return "\n".join(lines) + "\n"


def _passing_uv(commands: list[list[str]] | None = None):
    def run(command, **kwargs):
        if commands is not None:
            commands.append(command)
        return subprocess.CompletedProcess(command, 0, "Resolved 2 packages", None)
    return run


def _check(tmp_path: Path, lock: str, **kwargs) -> checks.LockPackReport:
    (tmp_path / "uv.lock").write_text(lock, encoding="utf-8")
    kwargs.setdefault("run", _passing_uv())
    return checks.check_lock_for_pack(tmp_path, uv="uv", python="/py", python_version=PY311, **kwargs)


# -- the checks ---------------------------------------------------------------------------------

def test_a_current_lock_of_pypi_wheels_passes(tmp_path):
    report = _check(tmp_path, _lock(
        _registry("pure", "pure-1.0-py3-none-any.whl"),
        _registry("native", "native-1.0-cp311-cp311-win_amd64.whl", "native-1.0-cp311-cp311-win_arm64.whl",
                  "native-1.0-cp311-cp311-macosx_11_0_arm64.whl", "native-1.0-cp311-cp311-macosx_10_9_x86_64.whl",
                  "native-1.0-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
                  "native-1.0-cp311-cp311-manylinux_2_17_aarch64.manylinux2014_aarch64.whl"),
        _registry("stable", "stable-1.0-cp39-abi3-win_amd64.whl", "stable-1.0-cp39-abi3-win_arm64.whl",
                  "stable-1.0-cp39-abi3-macosx_10_9_universal2.whl",
                  "stable-1.0-cp39-abi3-manylinux_2_28_x86_64.whl", "stable-1.0-cp39-abi3-manylinux_2_28_aarch64.whl"),
    ))
    assert report.errors == [] and report.warnings == []


def test_musllinux_wheels_do_not_serve_linux(tmp_path):
    # N.E.K.O runs on glibc, where a musllinux wheel does not install.
    report = _check(tmp_path, _lock(_registry(
        "musl", "musl-1.0-cp311-cp311-win_amd64.whl", "musl-1.0-cp311-cp311-win_arm64.whl",
        "musl-1.0-cp311-cp311-macosx_10_9_universal2.whl",
        "musl-1.0-cp311-cp311-musllinux_1_2_x86_64.whl", "musl-1.0-cp311-cp311-musllinux_1_2_aarch64.whl")))
    assert report.errors == []
    assert report.warnings == ["musl 1.0 has no wheel for Python 3.11 on Linux x86_64, Linux aarch64: "
                               "the plugin's dependencies will not install there."]


def test_the_lock_is_checked_in_the_given_environment_without_its_index(tmp_path, monkeypatch):
    monkeypatch.setenv("UV_FROZEN", "1")
    seen: list[dict] = []

    def run(command, **kwargs):
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, "", None)

    tools_env = {"PATH": "/tools", "UV_DEFAULT_INDEX": "https://dev-mirror.example/simple"}
    _check(tmp_path, _lock(_registry("pure", "pure-1.0-py3-none-any.whl")), run=run, env=tools_env)
    assert seen == [{"PATH": "/tools"}]


def test_the_lock_is_checked_offline_with_uv_against_pyproject(tmp_path, monkeypatch):
    commands: list[list[str]] = []
    environments: list[dict] = []
    monkeypatch.setenv("UV_INDEX_URL", "https://dev-mirror.example/simple")
    monkeypatch.setenv("UV_DEFAULT_INDEX", "https://dev-mirror.example/simple")

    def run(command, **kwargs):
        commands.append(command)
        environments.append(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, "", None)

    _check(tmp_path, _lock(_registry("pure", "pure-1.0-py3-none-any.whl")), run=run)
    assert commands == [[
        "uv", "lock", "--check", "--offline", "--no-config", "--no-python-downloads",
        "--python", "/py", "--color", "never", "--directory", str(tmp_path),
    ]]
    # The developer's index would make a lock taken from another index look stale.
    assert not any(name.upper().startswith("UV_INDEX") or name.upper() == "UV_DEFAULT_INDEX"
                   for name in environments[0])


def test_an_out_of_date_lock_blocks_packing(tmp_path):
    def stale(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "error: The lockfile at `uv.lock` needs to be updated", None)

    report = _check(tmp_path, _lock(_registry("pure", "pure-1.0-py3-none-any.whl")), run=stale)
    assert len(report.errors) == 1
    assert "out of date" in report.errors[0] and "uv lock" in report.errors[0]
    assert "needs to be updated" in report.errors[0]


def test_packing_without_uv_is_refused_rather_than_unchecked(tmp_path):
    (tmp_path / "uv.lock").write_text(_lock(_registry("pure", "pure-1.0-py3-none-any.whl")), encoding="utf-8")
    report = checks.check_lock_for_pack(tmp_path, uv=None, python_version=PY311)
    assert len(report.errors) == 1 and "uv is needed" in report.errors[0]


def test_a_package_with_only_a_source_archive_blocks_packing(tmp_path):
    report = _check(tmp_path, _lock(_registry("pure", "pure-1.0-py3-none-any.whl"), _registry("srconly")))
    assert len(report.errors) == 1
    assert report.errors[0].startswith("srconly 1.0 has no wheel")
    assert "Windows, macOS, Linux" in report.errors[0]


@pytest.mark.parametrize(("source", "said"), [
    ('{ git = "https://github.com/example/dep?rev=abc#abc" }', "comes from git"),
    ('{ path = "../dep" }', "local path"),
    ('{ directory = "../dep" }', "local path"),
    ('{ editable = "../dep" }', "local path"),
    ('{ url = "https://example.com/dep-1.0-py3-none-any.whl" }', "direct URL"),
])
def test_git_path_and_url_dependencies_block_packing(tmp_path, source, said):
    package = f'name = "dep"\nversion = "1.0"\nsource = {source}\nwheels = [{_PURE}]\n'
    report = _check(tmp_path, _lock(package))
    assert len(report.errors) == 1
    assert report.errors[0].startswith("dep 1.0 ") and said in report.errors[0]


def test_a_git_package_only_a_dev_group_needs_still_blocks_packing(tmp_path):
    # The host refuses the whole lock over it, needed at runtime or not.
    lock = _lock(_registry("pure", "pure-1.0-py3-none-any.whl")) + (
        '[package.dev-dependencies]\ndev = [{ name = "devgit" }]\n\n'
        '[[package]]\nname = "devgit"\nversion = "1.0"\nsource = { git = "https://github.com/x/devgit#abc" }\n'
    )
    report = _check(tmp_path, lock)
    assert len(report.errors) == 1 and report.errors[0].startswith("devgit 1.0 comes from git")


def test_what_only_the_host_package_needs_is_not_checked(tmp_path):
    host = (
        'name = "n-e-k-o"\nversion = "0.7"\nsource = { registry = "https://pypi.org/simple" }\n'
        'dependencies = [{ name = "hostonly" }]\n'
        'wheels = [{ url = "https://files.example/n_e_k_o-0.7-py3-none-any.whl", hash = "sha256:00", size = 1 }]\n'
    )
    report = _check(tmp_path, _lock(host, _registry("hostonly"), root_deps='{ name = "n-e-k-o" }'))
    assert report.errors == []


def test_another_index_blocks_packing_but_pypi_mirrors_do_not(tmp_path):
    report = _check(tmp_path, _lock(
        _registry("private", "private-1.0-py3-none-any.whl", registry="https://pypi.corp.example/simple"),
        _registry("mirrored", "mirrored-1.0-py3-none-any.whl", registry="https://pypi.tuna.tsinghua.edu.cn/simple/"),
    ))
    assert len(report.errors) == 1
    assert report.errors[0].startswith("private 1.0 ") and "https://pypi.corp.example/simple" in report.errors[0]


def test_missing_platform_wheels_only_warn_and_name_the_platforms(tmp_path):
    report = _check(tmp_path, _lock(_registry(
        "winonly", "winonly-1.0-cp311-cp311-win_amd64.whl", "winonly-1.0-cp311-cp311-win_arm64.whl")))
    assert report.errors == []
    assert report.warnings == ["winonly 1.0 has no wheel for Python 3.11 on macOS x86_64, macOS arm64, "
                               "Linux x86_64, Linux aarch64: the plugin's dependencies will not install there."]


def test_each_machine_needs_its_own_wheel(tmp_path):
    # An x86_64 wheel does not serve aarch64 users, who need the package as much.
    lock = _lock(_registry("armdep", "armdep-1.0-cp311-cp311-manylinux_2_17_x86_64.whl"),
                 root_deps='{ name = "armdep", marker = "sys_platform == \'linux\'" }')
    assert _check(tmp_path, lock).warnings == [
        "armdep 1.0 has no wheel for Python 3.11 on Linux aarch64: the plugin's dependencies will not install there."]
    lock = _lock(_registry("armdep", "armdep-1.0-cp311-cp311-manylinux_2_17_x86_64.whl"),
                 root_deps='{ name = "armdep", marker = "platform_machine == \'aarch64\'" }')
    assert _check(tmp_path, lock).warnings == [
        "armdep 1.0 has no wheel for Python 3.11 on Linux aarch64: the plugin's dependencies will not install there."]


def test_wheels_for_other_pythons_only_warn(tmp_path):
    report = _check(tmp_path, _lock(_registry(
        "newer", "newer-1.0-cp312-cp312-win_amd64.whl", "newer-1.0-cp312-cp312-macosx_11_0_arm64.whl",
        "newer-1.0-cp312-cp312-manylinux_2_17_x86_64.whl",
    )))
    assert report.errors == []
    assert report.warnings == ["newer 1.0 has no wheel for Python 3.11 on Windows AMD64, Windows ARM64, "
                               "macOS x86_64, macOS arm64, Linux x86_64, Linux aarch64: "
                               "the plugin's dependencies will not install there."]


def test_a_package_needed_on_one_platform_only_is_checked_there_only(tmp_path):
    lock = _lock(
        _registry("pywin32", "pywin32-1.0-cp311-cp311-win_amd64.whl", "pywin32-1.0-cp311-cp311-win_arm64.whl"),
        root_deps='{ name = "pywin32", marker = "sys_platform == \'win32\'" }',
    )
    report = _check(tmp_path, lock)
    assert report.errors == [] and report.warnings == []
    # And a source-only package needed nowhere N.E.K.O runs blocks nothing.
    lock = _lock(_registry("srconly"), root_deps='{ name = "srconly", marker = "sys_platform == \'emscripten\'" }')
    assert _check(tmp_path, lock).errors == []


def test_dependencies_reached_through_extras_are_checked(tmp_path):
    lock = _lock(
        _registry("base", "base-1.0-py3-none-any.whl")
        + '[package.optional-dependencies]\nfast = [{ name = "srconly" }]\n',
        _registry("srconly"),
        root_deps='{ name = "base", extra = ["fast"] }',
    )
    report = _check(tmp_path, lock)
    assert [error.split(" has ")[0] for error in report.errors] == ["srconly 1.0"]


def test_a_lock_that_excludes_the_hosts_python_blocks_with_that_reason(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    commands: list[list[str]] = []
    report = _check(
        tmp_path, _lock(_registry("pure", "pure-1.0-py3-none-any.whl"), requires_python=">=3.12"),
        run=_passing_uv(commands),
    )
    assert len(report.errors) == 1
    assert "requires Python >=3.12" in report.errors[0] and "3.11.9" in report.errors[0]
    # The lock's own, pyproject.toml has none: redo the lock.
    assert "requires-python in uv.lock" in report.errors[0] and "run `uv lock`" in report.errors[0]
    assert "Widen" not in report.errors[0]
    # pyproject.toml has none, so locking again gives the same range: add one.
    assert "Add a requires-python to pyproject.toml that includes Python 3.11" in report.errors[0]
    assert commands == []


@pytest.mark.parametrize(("project", "fix"), [
    ('requires-python = ">=3.10"', "is out of date: run `uv lock`"),
    # Written but wrong: point at it, adding another would duplicate the key.
    ('requires-python = ">=three"', "requires-python in pyproject.toml is not a valid version specifier"),
    ("requires-python = 310", "requires-python in pyproject.toml is not a valid version specifier"),
    (None, "Fix pyproject.toml so it can be read"),
])
def test_a_lock_narrower_than_its_project_says_what_to_fix(tmp_path, project, fix):
    if project is not None:
        (tmp_path / "pyproject.toml").write_text(
            f'[project]\nname = "demo"\nversion = "0.1.0"\n{project}\n', encoding="utf-8",
        )
    report = _check(tmp_path, _lock(_registry("pure", "pure-1.0-py3-none-any.whl"), requires_python=">=3.12"))
    (error,) = report.errors
    assert "requires-python in uv.lock" in error and fix in error
    assert "Add a requires-python" not in error


def test_a_project_excluding_the_hosts_python_blocks_before_its_lock_is_redone(tmp_path):
    # pyproject.toml raised requires-python, the lock (not redone yet) did not:
    # uv would fail on the interpreter, so say that rather than "out of date".
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\nrequires-python = ">=3.14"\n', encoding="utf-8",
    )
    commands: list[list[str]] = []
    report = _check(tmp_path, _lock(_registry("pure", "pure-1.0-py3-none-any.whl")), run=_passing_uv(commands))
    assert len(report.errors) == 1 and "requires Python >=3.14" in report.errors[0]
    assert "requires-python in pyproject.toml" in report.errors[0] and "Widen" in report.errors[0]
    # Not "out of date": uv lock --check would only fail on the interpreter.
    assert "out of date" not in report.errors[0]
    assert commands == []


def test_the_python_version_is_that_of_the_given_interpreter(tmp_path):
    asked: list[list[str]] = []

    def run(command, **kwargs):
        asked.append(command)
        if command[0] == "/other/python":
            return subprocess.CompletedProcess(command, 0, "3 12 4\n", None)
        return subprocess.CompletedProcess(command, 0, "", None)

    (tmp_path / "uv.lock").write_text(
        _lock(_registry("pure", "pure-1.0-py3-none-any.whl"), requires_python=">=3.12"), encoding="utf-8",
    )
    report = checks.check_lock_for_pack(tmp_path, uv="uv", python="/other/python", run=run)
    assert report.errors == [] and asked[0][0] == "/other/python"


def test_an_old_minor_pure_python_wheel_fits_a_newer_python(tmp_path):
    report = _check(tmp_path, _lock(_registry("old", "old-1.0-py38-none-any.whl")))
    assert report.errors == [] and report.warnings == []


def test_every_lock_entry_is_source_checked_even_with_a_shared_name_and_version(tmp_path):
    # uv keeps entries apart by source; a later registry entry must not hide the git one.
    git = 'name = "dep"\nversion = "1.0"\nsource = { git = "https://github.com/x/dep#abc" }\n'
    report = _check(tmp_path, _lock(git, _registry("dep", "dep-1.0-py3-none-any.whl")))
    assert [error.split(" comes ")[0] for error in report.errors] == ["dep 1.0"]


def test_a_dependency_for_another_machine_is_still_checked(tmp_path):
    # Whatever machine builds the package: aarch64 Linux users need it.
    lock = _lock(_registry("armonly"), root_deps='{ name = "armonly", marker = "platform_machine == \'aarch64\'" }')
    report = _check(tmp_path, lock)
    assert len(report.errors) == 1 and "armonly 1.0 has no wheel" in report.errors[0]
    assert "(Linux)" in report.errors[0]


def test_the_host_package_is_not_checked(tmp_path):
    host = 'name = "n-e-k-o"\nversion = "0.7"\nsource = { path = "../.." }\n'
    assert _check(tmp_path, _lock(host)).errors == []


# -- the build ----------------------------------------------------------------------------------

def _plugin(tmp_path: Path, *, lock: bool = True, rules: str = "") -> Path:
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nname = "Demo"\nversion = "0.1.0"\nentry = "demo:Plugin"\n', encoding="utf-8",
    )
    (plugin_dir / "__init__.py").write_text("class Plugin: pass\n", encoding="utf-8")
    (plugin_dir / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = ["pure>=1"]\n' + rules, encoding="utf-8",
    )
    if lock:
        (plugin_dir / "uv.lock").write_text(_lock(_registry("pure", "pure-1.0-py3-none-any.whl")), encoding="utf-8")
    dist = plugin_dir / "vendor" / "pure-1.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: pure\nVersion: 1.0\n", encoding="utf-8")
    (plugin_dir / "vendor" / "pure.py").write_text("", encoding="utf-8")
    return plugin_dir


@pytest.fixture
def lock_check(monkeypatch):
    """The builder's lock check with uv standing in: passing unless told otherwise."""
    state = {"run": _passing_uv(), "calls": []}

    def check(plugin_dir, *, uv, python, env=None):
        state["calls"].append((plugin_dir, uv, python))
        state["env"] = env
        return checks.check_lock_for_pack(plugin_dir, uv=uv or "uv", python=python, run=state["run"])

    monkeypatch.setattr(build_module, "check_lock_for_pack", check)
    return state


def _names(package: Path) -> set[str]:
    with zipfile.ZipFile(package) as archive:
        return set(archive.namelist())


def test_a_locked_plugin_is_packed_with_its_lock_and_without_vendor(tmp_path, lock_check):
    package = tmp_path / "demo.neko-plugin"
    result = build_plugin(_plugin(tmp_path), package)

    names = _names(package)
    assert "payload/plugins/demo/uv.lock" in names and "payload/plugins/demo/pyproject.toml" in names
    assert not any("/vendor/" in name for name in names)
    with zipfile.ZipFile(package) as archive:
        manifest = archive.read("payload/dependencies.toml").decode()
    assert "vendor_present = false" in manifest
    assert result.warnings == []
    assert len(lock_check["calls"]) == 1


def test_the_builder_checks_the_lock_in_the_callers_environment(tmp_path, lock_check):
    builder = build_module.PluginBuilder(lock_env={"PATH": "/tools"})
    builder.build_plugin(_plugin(tmp_path), tmp_path / "demo.neko-plugin")
    assert lock_check["env"] == {"PATH": "/tools"}


def test_include_vendor_packs_vendor_too_with_the_vendor_rules(tmp_path, lock_check):
    package = tmp_path / "demo.neko-plugin"
    build_plugin(_plugin(tmp_path), package, include_vendor=True)

    names = _names(package)
    assert "payload/plugins/demo/vendor/pure.py" in names and "payload/plugins/demo/uv.lock" in names
    # vendor/ is what the host uses then: the lock is not checked.
    assert lock_check["calls"] == []


def test_build_rules_can_not_leave_the_lock_out(tmp_path, lock_check):
    plugin_dir = _plugin(tmp_path, rules='[tool.neko.build]\nexclude = ["uv.lock", "pyproject.toml"]\n')
    package = tmp_path / "demo.neko-plugin"
    build_plugin(plugin_dir, package)
    assert {"payload/plugins/demo/uv.lock", "payload/plugins/demo/pyproject.toml"} <= _names(package)


def test_a_failed_lock_check_blocks_the_build_with_every_reason(tmp_path, lock_check):
    plugin_dir = _plugin(tmp_path)
    (plugin_dir / "uv.lock").write_text(_lock(_registry("pure"), _registry(
        "private", "private-1.0-py3-none-any.whl", registry="https://pypi.corp.example/simple",
    )), encoding="utf-8")
    package = tmp_path / "demo.neko-plugin"
    with pytest.raises(ValueError) as raised:
        build_plugin(plugin_dir, package)
    message = str(raised.value)
    assert message.startswith("demo: can not pack the plugin with its uv.lock")
    assert "pure 1.0 has no wheel" in message and "private 1.0 comes from the package index" in message
    assert not package.exists()


def test_lock_warnings_reach_the_build_result(tmp_path, lock_check):
    plugin_dir = _plugin(tmp_path)
    (plugin_dir / "uv.lock").write_text(
        _lock(_registry("pure", "pure-1.0-cp311-cp311-win_amd64.whl")), encoding="utf-8",
    )
    result = build_plugin(plugin_dir, tmp_path / "demo.neko-plugin")
    assert len(result.warnings) == 1
    assert result.warnings[0].startswith("demo: pure 1.0 has no wheel for Python")


def test_a_plugin_without_a_lock_still_needs_its_vendor(tmp_path, lock_check):
    plugin_dir = _plugin(tmp_path, lock=False)
    package = tmp_path / "demo.neko-plugin"
    build_plugin(plugin_dir, package)
    assert "payload/plugins/demo/vendor/pure.py" in _names(package)
    assert lock_check["calls"] == []

    import shutil
    shutil.rmtree(plugin_dir / "vendor")
    with pytest.raises(ValueError, match="vendor/ is missing"):
        build_plugin(plugin_dir, tmp_path / "other.neko-plugin")


def test_a_locked_plugin_needs_no_vendor_to_be_packed(tmp_path, lock_check):
    import shutil

    plugin_dir = _plugin(tmp_path)
    shutil.rmtree(plugin_dir / "vendor")
    package = tmp_path / "demo.neko-plugin"
    build_plugin(plugin_dir, package)
    assert "payload/plugins/demo/uv.lock" in _names(package)


def test_the_cli_prints_warnings_and_passes_include_vendor(tmp_path, monkeypatch, capsys):
    import argparse
    from types import SimpleNamespace

    from plugin.neko_plugin_cli.commands import build_cmd

    calls = []

    def fake_build(plugin_dir, output_path, *, keep_staging, include_vendor):
        calls.append(include_vendor)
        return SimpleNamespace(
            plugin_id="demo", package_path=output_path, staging_dir=None, warnings=["demo: something to know"],
        )

    monkeypatch.setattr(build_cmd.core, "build_plugin", fake_build)
    args = argparse.Namespace(out=None, keep_staging=False, include_vendor=True)
    assert build_cmd._handle_single(args, plugin_dirs=[tmp_path / "demo"], target_dir=tmp_path) == 0
    assert calls == [True]
    assert "[WARN] demo: something to know" in capsys.readouterr().err


def test_a_lock_without_dependencies_to_install_packs_as_before(tmp_path, lock_check, monkeypatch):
    # `uv init` gives every plugin a lock; with nothing for the host to
    # install from it, packing needs no uv and checks nothing.
    plugin_dir = _plugin(tmp_path)
    (plugin_dir / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = ["n-e-k-o"]\n', encoding="utf-8",
    )
    (plugin_dir / "uv.lock").write_text(_lock(
        'name = "devtool"\nversion = "1.0"\nsource = { git = "https://github.com/x/devtool#abc" }\n',
        root_deps="",
    ), encoding="utf-8")
    from plugin.neko_plugin_cli.core import vendor_sync
    monkeypatch.setattr(vendor_sync, "_find_uv", lambda: None)
    package = tmp_path / "demo.neko-plugin"
    build_plugin(plugin_dir, package)
    assert lock_check["calls"] == []
    assert "payload/plugins/demo/uv.lock" in _names(package)


def test_include_vendor_with_vendor_left_out_by_rules_checks_the_lock(tmp_path, lock_check):
    plugin_dir = _plugin(tmp_path, rules='[tool.neko.build]\nexclude_dirs = ["vendor"]\n')

    def stale(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "needs to be updated", None)

    lock_check["run"] = stale
    with pytest.raises(ValueError, match="out of date"):
        build_plugin(plugin_dir, tmp_path / "demo.neko-plugin", include_vendor=True)
    assert len(lock_check["calls"]) == 1


def test_a_build_without_the_tools_refuses_the_lock_with_the_reason(tmp_path, lock_check):
    from plugin.neko_plugin_cli.core.build import PluginBuilder

    builder = PluginBuilder(source_only=True, lock_tools_error="the plugin tools could not be prepared (offline)")
    with pytest.raises(ValueError, match="could not be prepared"):
        builder.build_plugin(_plugin(tmp_path), tmp_path / "demo.neko-plugin")
    assert lock_check["calls"] == []
