"""`neko-plugin sync` of a plugin with a uv.lock: the host's uv commands, staged and swapped (no real uv)."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess

import pytest

from plugin.neko_plugin_cli.core import vendor_sync
from plugin.neko_plugin_cli.core.vendor_sync import lock_index_url, sync_vendor

pytestmark = pytest.mark.plugin_unit

_LOCK = """version = 1
requires-python = ">=3.10"

[[package]]
name = "demo"
version = "0.1.0"
source = { virtual = "." }
dependencies = [{ name = "orjson" }]

[[package]]
name = "orjson"
version = "3.13.0"
source = { registry = "https://pypi.org/simple" }
wheels = [{ url = "https://files.example/orjson-3.13.0-py3-none-any.whl", hash = "sha256:00", size = 1 }]
"""


class FakeUv:
    """subprocess.run standing in for uv: export writes the list, install fills --target."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.envs: list[dict[str, str]] = []
        self.fail_install = False
        self.stale = False

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        self.envs.append(kwargs.get("env") or {})
        if command[1] == "lock":
            return subprocess.CompletedProcess(command, 1 if self.stale else 0, "needs to be updated", None)
        if command[1] == "export":
            Path(command[command.index("--output-file") + 1]).write_text(
                "orjson==3.13.0 \\\n    --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8",
            )
            return subprocess.CompletedProcess(command, 0, "", None)
        if self.fail_install:
            return subprocess.CompletedProcess(command, 1, "error: no wheel for this platform", None)
        target = Path(command[command.index("--target") + 1])
        dist = target / "orjson-3.13.0.dist-info"
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: orjson\nVersion: 3.13.0\n", encoding="utf-8")
        (target / "orjson.py").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, " + orjson==3.13.0\n", None)


@pytest.fixture
def uv(monkeypatch, tmp_path):
    fake = FakeUv()
    monkeypatch.setattr(vendor_sync.subprocess, "run", fake)
    monkeypatch.setattr(vendor_sync, "_lock_dir", lambda: tmp_path / "locks")
    (tmp_path / "locks").mkdir()
    for name in ("UV_DEFAULT_INDEX", "UV_INDEX_URL", "UV_INDEX", "UV_EXTRA_INDEX_URL"):
        monkeypatch.delenv(name, raising=False)
    return fake


@pytest.fixture
def plugin_dir(tmp_path):
    directory = tmp_path / "demo"
    directory.mkdir()
    (directory / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = ["orjson>=3"]\n', encoding="utf-8",
    )
    (directory / "uv.lock").write_text(_LOCK, encoding="utf-8")
    old = directory / "vendor" / "dropped_pkg"
    old.mkdir(parents=True)
    (old / "__init__.py").write_text("", encoding="utf-8")
    return directory


def _sync(plugin_dir: Path, **kwargs) -> int:
    kwargs.setdefault("uv_executable", "/bin/uv")
    return sync_vendor(plugin_dir, python="/host/python", use_lock=True, clean=False, **kwargs)


def test_a_locked_plugin_installs_the_lock_with_the_hosts_uv_arguments(uv, plugin_dir):
    assert _sync(plugin_dir) == 0

    check, export, install = uv.commands
    assert check[:4] == ["/bin/uv", "lock", "--check", "--offline"]
    assert check[check.index("--python") + 1] == "/host/python"
    assert export[:2] == ["/bin/uv", "export"]
    for switch in ("--no-config", "--frozen", "--no-default-groups", "--no-emit-project"):
        assert switch in export
    assert export[export.index("--directory") + 1] == str(plugin_dir)
    assert export[export.index("--prune") + 1] == "n-e-k-o"
    assert install[:3] == ["/bin/uv", "pip", "install"]
    for switch in ("--no-config", "--require-hashes", "--no-deps", "--no-python-downloads"):
        assert switch in install
    assert install[install.index("--only-binary") + 1] == ":all:"
    assert install[install.index("--python") + 1] == "/host/python"
    # Into a staging directory, never vendor/ itself.
    assert Path(install[install.index("--target") + 1]).name.startswith(".vendor.staging")


def test_the_lock_replaces_vendor_entirely(uv, plugin_dir):
    # Without --clean too: what the lock dropped goes away.
    assert _sync(plugin_dir) == 0
    vendor = plugin_dir / "vendor"
    assert (vendor / "orjson-3.13.0.dist-info").is_dir()
    assert not (vendor / "dropped_pkg").exists()
    assert sorted(path.name for path in plugin_dir.iterdir()) == ["pyproject.toml", "uv.lock", "vendor"]


def test_a_failed_install_leaves_vendor_as_it_was(uv, plugin_dir):
    uv.fail_install = True
    assert _sync(plugin_dir) == 1
    assert sorted(path.name for path in (plugin_dir / "vendor").iterdir()) == ["dropped_pkg"]
    assert sorted(path.name for path in plugin_dir.iterdir()) == ["pyproject.toml", "uv.lock", "vendor"]


def test_uv_gets_one_index_and_none_of_the_developers_others(uv, plugin_dir, monkeypatch):
    monkeypatch.setenv("UV_INDEX_URL", "https://dev-mirror.example/simple")
    monkeypatch.setenv("UV_EXTRA_INDEX_URL", "https://extra.example/simple")
    monkeypatch.setenv("PIP_INDEX_URL", "https://pip.example/simple")
    assert _sync(plugin_dir) == 0
    check_env, *install_envs = uv.envs
    # The lock check needs no index at all.
    assert not {"UV_DEFAULT_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL", "PIP_INDEX_URL"} & set(check_env)
    for env in install_envs:
        assert env["UV_DEFAULT_INDEX"] == "https://dev-mirror.example/simple"
        assert not {"UV_INDEX_URL", "UV_EXTRA_INDEX_URL", "PIP_INDEX_URL"} & set(env)

    uv.envs.clear()
    assert _sync(plugin_dir, index_url="https://chosen.example/simple") == 0
    assert {env["UV_DEFAULT_INDEX"] for env in uv.envs[1:]} == {"https://chosen.example/simple"}


def test_an_out_of_date_lock_is_refused_instead_of_installed(uv, plugin_dir, capsys):
    uv.stale = True
    assert _sync(plugin_dir) == 1
    assert [command[1] for command in uv.commands] == ["lock"]
    assert "run `uv lock`" in capsys.readouterr().err
    assert (plugin_dir / "vendor" / "dropped_pkg").is_dir()


def test_the_developers_default_index_else_pypi():
    assert lock_index_url({}) == "https://pypi.org/simple"
    assert lock_index_url({"uv_index_url": "https://a.example/simple"}) == "https://a.example/simple"
    assert lock_index_url({
        "UV_INDEX_URL": "https://a.example/simple", "UV_DEFAULT_INDEX": "https://b.example/simple",
    }) == "https://b.example/simple"


def test_a_lock_needs_uv(uv, plugin_dir, monkeypatch, capsys):
    monkeypatch.setattr(vendor_sync, "_find_uv", lambda: None)
    assert sync_vendor(plugin_dir, use_lock=True) == 1
    assert "only uv can install" in capsys.readouterr().err
    assert uv.commands == []  # and never pip
    assert (plugin_dir / "vendor" / "dropped_pkg").is_dir()


def test_git_and_path_sources_are_refused_before_uv_runs(uv, plugin_dir, capsys):
    (plugin_dir / "uv.lock").write_text(_LOCK.replace(
        'source = { registry = "https://pypi.org/simple" }', 'source = { git = "https://github.com/x/orjson" }',
    ), encoding="utf-8")
    assert _sync(plugin_dir) == 1
    assert uv.commands == []
    assert "do not come from a package index" in capsys.readouterr().err


def test_without_a_lock_the_declared_dependencies_install_as_before(uv, plugin_dir):
    (plugin_dir / "uv.lock").unlink()
    assert _sync(plugin_dir) == 0
    (command,) = uv.commands
    assert command[:3] == ["/bin/uv", "pip", "install"]
    assert "--upgrade" in command and "orjson>=3" in command and "--require-hashes" not in command
    # Installed on top of the old vendor/, as before.
    assert (plugin_dir / "vendor" / "dropped_pkg").is_dir()


def test_the_lock_is_not_used_unless_asked(uv, plugin_dir):
    # The workbench's project sync still installs the declared requirements.
    assert sync_vendor(plugin_dir, python="/host/python", uv_executable="/bin/uv", clean=False) == 0
    assert [command[1] for command in uv.commands] == ["pip"]
    assert "--require-hashes" not in uv.commands[0]


def test_the_sync_command_installs_from_the_lock(monkeypatch, tmp_path):
    from plugin.neko_plugin_cli.commands import deps_cmd

    seen = {}
    monkeypatch.setattr(deps_cmd, "resolve_plugin_dir_candidate", lambda plugin, defaults: tmp_path)
    monkeypatch.setattr(deps_cmd, "sync_vendor", lambda plugin_dir, **kwargs: seen.update(kwargs) or 0)
    args = argparse.Namespace(
        plugin="demo", python="/py", clean=False, keep_empty_vendor=False,
        _defaults=argparse.Namespace(repo_root=tmp_path),
    )
    assert deps_cmd.handle_sync(args) == 0
    assert seen["use_lock"] is True


def test_a_lock_excluding_the_target_python_is_refused_with_that_reason(uv, plugin_dir, monkeypatch, capsys):
    monkeypatch.setattr(vendor_sync, "interpreter_version", lambda python: (3, 11, 9))
    (plugin_dir / "uv.lock").write_text(_LOCK.replace(">=3.10", ">=3.14"), encoding="utf-8")
    assert _sync(plugin_dir) == 1
    err = capsys.readouterr().err
    assert "requires Python >=3.14 (requires-python in uv.lock)" in err and "run `uv lock`" in err
    assert uv.commands == []


@pytest.mark.parametrize("external", ['[]', '["n-e-k-o"]'])
def test_a_lock_with_nothing_to_install_syncs_as_without_one(uv, plugin_dir, monkeypatch, capsys, external):
    # As pack decides: the host installs nothing from such a lock, so no uv,
    # no lock check, and a hand-made vendor/ is kept.
    (plugin_dir / "pyproject.toml").write_text(
        f'[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = {external}\n', encoding="utf-8",
    )
    uv.stale = True
    monkeypatch.setattr(vendor_sync, "_find_uv", lambda: None)
    assert sync_vendor(plugin_dir, python="/host/python", use_lock=True, clean=False) == 0
    assert uv.commands == []
    assert (plugin_dir / "vendor" / "dropped_pkg").is_dir()
    # What is left there would be packed: say so, and how to empty it.
    assert "[WARN] demo: vendor/ still holds files and will be packed" in capsys.readouterr().err

    # Not for a plugin synced from requirements.txt, which never used the lock.
    (plugin_dir / "requirements.txt").write_text("", encoding="utf-8")
    assert sync_vendor(plugin_dir, python="/host/python", use_lock=True, clean=False) == 0
    assert "--clean" not in capsys.readouterr().err
    (plugin_dir / "requirements.txt").unlink()

    (plugin_dir / "vendor" / "dropped_pkg" / "__init__.py").unlink()
    assert sync_vendor(plugin_dir, python="/host/python", use_lock=True, clean=False) == 0
    assert "--clean" not in capsys.readouterr().err
