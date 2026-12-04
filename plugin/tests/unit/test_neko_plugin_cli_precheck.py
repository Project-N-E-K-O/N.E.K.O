"""Unit tests for the pre-release check aggregation (lint, sync, release check)."""

from __future__ import annotations

import functools
import json
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from plugin.neko_plugin_cli import cli as neko_plugin_cli
from plugin.neko_plugin_cli.commands import precheck_cmd
from plugin.neko_plugin_cli.commands.validate_cmd import validate_plugin_dir
from plugin.neko_plugin_cli.core.lint import RUFF_LINT_SPEC, ruff_command

pytestmark = pytest.mark.plugin_unit

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_embedded_cli_does_not_reconfigure_redirected_standard_streams(monkeypatch):
    import io
    import sys

    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="backslashreplace")
    monkeypatch.setattr(sys, "stdout", stream)
    with pytest.raises(SystemExit):
        neko_plugin_cli.main(["--help"])
    assert stream.encoding == "cp1252"
    assert stream.errors == "backslashreplace"


def _make_plugin_dir(tmp_path: Path, plugin_id: str = "pre_demo") -> Path:
    plugin_dir = tmp_path / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                f'id = "{plugin_id}"',
                'name = "Pre Demo"',
                'version = "0.0.1"',
                'type = "plugin"',
                f'entry = "plugin.plugins.{plugin_id}:DemoPlugin"',
                "",
                "[plugin.sdk]",
                'recommended = ">=0.1.0,<0.2.0"',
                'supported = ">=0.1.0,<0.3.0"',
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    return plugin_dir


@pytest.fixture(autouse=True)
def _market_ruff_command(monkeypatch: pytest.MonkeyPatch) -> None:
    # A packaged N.E.K.O. sets this for its CLI children; the Market CI command is the default.
    monkeypatch.delenv("NEKO_PLUGIN_UV", raising=False)


def test_ruff_command_pins_version_and_target() -> None:
    command = ruff_command("some/dir")
    assert command[0] == "uvx"
    assert command[1] == f"ruff=={RUFF_LINT_SPEC.version}"
    assert command[-1] == "some/dir"
    assert "--select" in command and "E4,E7,E9,F,I" in command


@pytest.mark.parametrize("workflow", ["plugin-market-verify.yml", "plugin-market-release.yml"])
def test_market_workflows_run_the_pinned_ruff_command(workflow: str) -> None:
    # The local precheck must use the same pinned invocation as Market CI.
    steps = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    )["jobs"][workflow.removesuffix(".yml").removeprefix("plugin-market-")]["steps"]
    run = next(step["run"] for step in steps if step["name"] == "Ruff check")
    target = "plugin-repo/${MARKET_PLUGIN_DIRECTORY}"
    assert shlex.split(run) == ruff_command(target)


def test_validate_plugin_dir_flags_symbolic_links(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    try:
        (plugin_dir / "link.py").symlink_to(plugin_dir / "__init__.py")
    except OSError as exc:
        pytest.skip(f"this environment cannot create symlinks: {exc}")
    issues = validate_plugin_dir(plugin_dir)
    assert any(
        severity == "error" and "symbolic links" in message for severity, message in issues
    )


def test_validate_plugin_dir_ignores_vendor_links(tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    vendor = plugin_dir / "vendor"
    vendor.mkdir()
    try:
        (vendor / "link.py").symlink_to(plugin_dir / "__init__.py")
    except OSError as exc:
        pytest.skip(f"this environment cannot create symlinks: {exc}")
    issues = validate_plugin_dir(plugin_dir)
    assert not [
        message for severity, message in issues if severity == "error" and "symbolic links" in message
    ]


class _Completed:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _run_precheck(
    monkeypatch: pytest.MonkeyPatch, plugin_dir: Path, results: list[_Completed]
) -> tuple[int, list[list[str]]]:
    calls: list[list[str]] = []
    real_run = precheck_cmd.subprocess.run

    def fake_run(argv, **kwargs):
        if argv[0] == "git":
            # The repository diagnosis reads git through the same module.
            return real_run(argv, **kwargs)
        calls.append(list(argv))
        return results[len(calls) - 1]

    monkeypatch.setattr(precheck_cmd.subprocess, "run", fake_run)
    exit_code = neko_plugin_cli.main(["precheck", str(plugin_dir), "--json"])
    return exit_code, calls


def test_precheck_runs_the_three_ci_gates_in_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    exit_code, calls = _run_precheck(monkeypatch, plugin_dir, [_Completed(0), _Completed(0), _Completed(0)])
    assert exit_code == 0
    stages = [[part for part in argv if part in {"lint", "sync", "check"}] for argv in calls]
    assert stages == [["lint"], ["sync"], ["check"]]
    assert "--release" in calls[2]
    assert "--clean" in calls[1]


def test_precheck_stops_after_a_failing_gate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    exit_code, calls = _run_precheck(monkeypatch, plugin_dir, [_Completed(1, stderr="boom")])
    assert exit_code == 1
    assert len(calls) == 1


def test_child_stages_can_import_the_checkout_from_the_plugin_directory(monkeypatch):
    import sys
    from types import SimpleNamespace

    monkeypatch.chdir(REPO_ROOT / "plugin")
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setattr(precheck_cmd, "_stage_argv", lambda *_a: [
        sys.executable, "-S", "-c", "import plugin; print(plugin.__file__)",
    ])
    args = SimpleNamespace(_defaults=SimpleNamespace(repo_root=REPO_ROOT))
    result = precheck_cmd._run_stage("lint", ".", args, capture=True)
    assert result.passed
    assert str(REPO_ROOT / "plugin" / "__init__.py") in result.output


def test_release_check_output_stays_relative_to_the_callers_directory(monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    args = SimpleNamespace(target_dir="reports", skip_tests=False)
    command = precheck_cmd._stage_argv("release-check", "/plugin", args)
    assert command[command.index("--target-dir") + 1] == str(tmp_path / "reports")


def test_precheck_json_report_keeps_its_shape_when_the_directory_is_unknown(
    tmp_path: Path, capsys
) -> None:
    exit_code = neko_plugin_cli.main(["precheck", str(tmp_path / "nope"), "--json"])
    captured = capsys.readouterr()
    assert exit_code == 1
    report = json.loads(captured.out.strip().splitlines()[-1])
    assert report["passed"] is False
    assert report["plugin_id"] is None
    assert report["environment_issues"] == []
    assert [stage["name"] for stage in report["stages"]] == ["lint"]


def test_precheck_json_report_shape(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    exit_code, _ = _run_precheck(
        monkeypatch, plugin_dir, [_Completed(0), _Completed(0), _Completed(1, stdout="tests failed")]
    )
    captured = capsys.readouterr()
    assert exit_code == 1
    report = json.loads(captured.out.strip().splitlines()[-1])
    assert report["passed"] is False
    assert report["plugin_id"] == "pre_demo"
    assert [stage["name"] for stage in report["stages"]] == ["lint", "sync", "release-check"]
    assert report["stages"][-1]["passed"] is False
    assert "tests failed" in report["stages"][-1]["output"]
    assert report["ruff_version"] == RUFF_LINT_SPEC.version
    assert isinstance(report["environment_issues"], list)



def test_precheck_prints_environment_issues_without_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    plugin_dir = _make_plugin_dir(tmp_path)
    monkeypatch.setattr(
        precheck_cmd, "_diagnose_repository", lambda *_args, **_kwargs: [("warning", "git status failed")]
    )
    monkeypatch.setattr(precheck_cmd.subprocess, "run", lambda argv, **kwargs: _Completed(0))
    assert neko_plugin_cli.main(["precheck", str(plugin_dir)]) == 0
    out = capsys.readouterr().out
    assert "[WARNING] git status failed" in out
    assert "precheck passed" in out


@pytest.mark.parametrize("from_precheck", [True, False])
def test_precheck_sync_keeps_hand_maintained_vendor_without_external_dependencies(
    tmp_path: Path, from_precheck: bool,
) -> None:
    # precheck only cleans by default, like publish: an explicitly empty
    # dependency list must not empty vendor/ there; an explicit sync --clean may.
    import argparse

    plugin_dir = _make_plugin_dir(tmp_path, "keep_vendor")
    (plugin_dir / "pyproject.toml").write_text(
        '[project]\nname = "keep_vendor"\nversion = "0.1.0"\ndependencies = []\n',
        encoding="utf-8",
    )
    vendor_file = plugin_dir / "vendor" / "local.py"
    vendor_file.parent.mkdir()
    vendor_file.write_text("value = 1\n", encoding="utf-8")
    if from_precheck:
        argv = precheck_cmd._stage_argv(
            precheck_cmd.STAGE_SYNC, str(plugin_dir), argparse.Namespace(),
        )[3:]  # drop "<python> -m plugin.neko_plugin_cli.cli"
        assert argv[0] == "sync"
    else:
        argv = ["sync", str(plugin_dir), "--clean"]

    assert neko_plugin_cli.main(argv) == 0
    assert vendor_file.is_file() is from_precheck


def test_ruff_command_runs_through_a_configured_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    # Packaged N.E.K.O. builds prepare uv without uvx and point the CLI at it.
    from plugin.neko_plugin_cli.core.lint import UV_EXECUTABLE_ENV

    monkeypatch.setenv(UV_EXECUTABLE_ENV, "/tools/uv")
    command = ruff_command("some/dir")
    assert command[:4] == ["/tools/uv", "tool", "run", f"ruff=={RUFF_LINT_SPEC.version}"]
    monkeypatch.delenv(UV_EXECUTABLE_ENV)
    assert ruff_command("some/dir")[:2] == ["uvx", f"ruff=={RUFF_LINT_SPEC.version}"]



# Market CI sorts every non-stdlib import here as third-party: ``plugin.sdk``, the plugin's own
# top-level module and its own package alike (see ``core.lint.ruff_command``).
_CI_SORTED_IMPORTS = """import json

import helpers_mod
import requests
from lint_demo import helpers_mod as own
from plugin.sdk import plugin as sdk_plugin

print(json, helpers_mod, requests, own, sdk_plugin)
"""
# Sorted as ruff sorts it for a plugin under ``plugin/plugins`` of a N.E.K.O checkout.
_CHECKOUT_SORTED_IMPORTS = """import json

import helpers_mod
import requests
from lint_demo import helpers_mod as own

from plugin.sdk import plugin as sdk_plugin

print(json, helpers_mod, requests, own, sdk_plugin)
"""


@functools.cache
def _ruff_is_available() -> bool:
    # Probed once per session: without network uvx retries until the timeout.
    if shutil.which("uvx") is None:
        return False
    try:
        probe = subprocess.run(
            ["uvx", f"ruff=={RUFF_LINT_SPEC.version}", "--version"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


def _write_lint_demo(plugin_dir: Path, source: str) -> None:
    (plugin_dir / "sub").mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text('[plugin]\nid = "lint_demo"\n', encoding="utf-8")
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    (plugin_dir / "helpers_mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (plugin_dir / "probe.py").write_text(source, encoding="utf-8")
    (plugin_dir / "sub" / "__init__.py").write_text("", encoding="utf-8")
    (plugin_dir / "sub" / "inner.py").write_text(source, encoding="utf-8")


@pytest.mark.parametrize(
    ("source", "ci_exit_code"),
    [
        pytest.param(_CI_SORTED_IMPORTS, 0, id="ci-sorted"),
        pytest.param(_CHECKOUT_SORTED_IMPORTS, 1, id="checkout-sorted"),
    ],
)
@pytest.mark.parametrize(
    "caller", ["from the repository root", "from the plugin directory", "inside a N.E.K.O checkout"]
)
def test_lint_sorts_imports_as_market_ci_from_any_directory_and_layout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caller: str, source: str, ci_exit_code: int
) -> None:
    if not _ruff_is_available():
        pytest.skip(f"ruff {RUFF_LINT_SPEC.version} cannot be run through uvx here")
    # Market CI's workspace: the N.E.K.O checkout and the plugin repository side by side, the
    # plugin at the root of its repository (the default plugin-directory).
    workspace = tmp_path / "workspace"
    (workspace / "neko" / "plugin").mkdir(parents=True)
    _write_lint_demo(workspace / "plugin-repo", source)
    ci = subprocess.run(
        ruff_command("plugin-repo/"), cwd=workspace, capture_output=True, text=True, check=False
    )
    assert ci.returncode == ci_exit_code, ci.stdout + ci.stderr

    if caller == "inside a N.E.K.O checkout":
        # The layout the docs develop plugins in: ruff walks up the __init__.py files to ``plugin``.
        checkout = tmp_path / "checkout"
        plugins = checkout / "plugin" / "plugins"
        plugins.mkdir(parents=True)
        (checkout / "plugin" / "__init__.py").write_text("", encoding="utf-8")
        (plugins / "__init__.py").write_text("", encoding="utf-8")
        plugin_dir = plugins / "lint_demo"
        _write_lint_demo(plugin_dir, source)
        cwd = checkout
    else:
        plugin_dir = tmp_path / "standalone" / "lint_demo"
        _write_lint_demo(plugin_dir, source)
        cwd = REPO_ROOT if caller == "from the repository root" else plugin_dir
        assert (cwd / "plugin" / "__init__.py").is_file() or cwd == plugin_dir
    monkeypatch.chdir(cwd)
    assert neko_plugin_cli.main(["lint", str(plugin_dir)]) == ci_exit_code


def test_lint_runs_the_market_ci_command_with_only_import_sorting_added() -> None:
    plain = ruff_command("some/dir")
    sorted_as_ci = ruff_command("some/dir", sort_imports_as_market_ci=True)
    at = plain.index("--isolated") + 1
    assert sorted_as_ci == [
        *plain[:at],
        "--config",
        "src = []",
        "--config",
        "lint.isort.detect-same-package = false",
        *plain[at:],
    ]
