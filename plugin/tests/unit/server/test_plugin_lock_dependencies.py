"""Installing an installed plugin's uv.lock dependencies into vendor/ (no real uv or network)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
import sys

import pytest

from plugin.neko_plugin_cli.core import uv_lock_install as lock_install
from plugin.server.application import plugin_lock_dependencies as deps
from plugin.server.application.plugins import operation_lock
from plugin.server.infrastructure.plugin_tool_runtime import ToolRuntime

pytestmark = pytest.mark.plugin_unit
# The fixture replaces it; one test needs the real best-effort refresh.
_REAL_REFRESH = deps._refresh_registry

_LOCK = """version = 1

[[package]]
name = "orjson"
version = "3.13.0"
source = { registry = "https://pypi.org/simple" }
wheels = [
    { url = "https://files.example/orjson-3.13.0-py3-none-any.whl", size = 130518 },
]
"""


def _write_export(cmd: list[str], text: str) -> None:
    Path(cmd[cmd.index("--output-file") + 1]).write_text(text, encoding="utf-8")


class FakeUv:
    """Stands in for uv: records commands, installs dist-info into --target."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.envs: list[dict[str, str]] = []
        self.install_error: str | None = None
        self.installed = [("orjson", "3.13.0")]

    def __call__(self, cmd, *, label, env, cancel, deadline):
        self.commands.append(cmd)
        self.envs.append(env)
        if cmd[1] == "export":
            _write_export(cmd, "orjson==3.13.0 \\\n    --hash=sha256:" + "0" * 64 + "\n")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "--dry-run" in cmd:
            lines = "".join(f" + {name}=={version}\n" for name, version in self.installed)
            return subprocess.CompletedProcess(cmd, 0, "", f"Would install 1 package\n{lines}")
        if self.install_error is not None:
            return subprocess.CompletedProcess(cmd, 1, "", self.install_error)
        target = Path(cmd[cmd.index("--target") + 1])
        for name, version in self.installed:
            dist = target / f"{name}-{version}.dist-info"
            dist.mkdir(parents=True)
            (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        return subprocess.CompletedProcess(cmd, 0, "", " + orjson==3.13.0\n")


@pytest.fixture
def plugin_dir(tmp_path, monkeypatch):
    exec_root = tmp_path / "plugins"
    directory = exec_root / "demo"
    directory.mkdir(parents=True)
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))
    (directory / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
    (directory / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "1"\ndependencies = ["orjson>=3"]\n', encoding="utf-8",
    )
    (directory / "uv.lock").write_text(_LOCK, encoding="utf-8")
    return directory


@pytest.fixture
def uv(monkeypatch, plugin_dir):
    fake = FakeUv()
    refreshed: list[str] = []

    async def refresh(plugin_id):
        refreshed.append(plugin_id)

    def passthrough(function):
        return function

    monkeypatch.setattr(deps, "_tasks", {})
    monkeypatch.setattr(deps, "run_tool_command", fake)
    async def runtime(**_kwargs):
        return ToolRuntime(sys.executable, "uv", {"UV_INDEX_URL": "https://dev.invalid"}, None, False)

    monkeypatch.setattr(deps, "ensure_tool_runtime", runtime)

    async def official_index():
        return "https://pypi.org/simple"

    # Never the user's saved choice or a network probe.
    monkeypatch.setattr(deps, "plugin_dependency_index_url", official_index)
    monkeypatch.setattr(deps, "_plugin_dir", lambda _plugin_id: plugin_dir)
    monkeypatch.setattr(deps, "_refresh_registry", refresh)
    monkeypatch.setattr(operation_lock, "serialized_plugin_operation", passthrough)
    fake.refreshed = refreshed
    return fake


async def _run(confirm: str | None = None) -> dict[str, object]:
    await deps.request_dependency_install("demo", confirm_lock_sha256=confirm)
    await deps._tasks["demo"].runner
    return await deps.get_dependency_status("demo")


def _leftovers(plugin_dir: Path) -> list[str]:
    vendor_root = plugin_dir.parent / ".v"
    if not vendor_root.is_dir():
        return []
    return sorted(
        path.name
        for path in vendor_root.iterdir()
        if path.name.startswith((".staging-", ".backup-"))
    )


def test_plan_lists_packages_with_sizes_and_waits_for_confirmation(uv, plugin_dir):
    status = asyncio.run(_run())

    assert status["state"] == "awaiting_confirmation"
    assert status["pending"] is True
    assert status["packages"] == [{"name": "orjson", "version": "3.13.0", "size": 130518}]
    assert status["total_size"] == 130518 and status["size_complete"] is True
    assert status["lock_sha256"] == lock_install.lock_sha256(plugin_dir)
    # Planning never installs.
    assert [cmd[1] for cmd in uv.commands] == ["export", "pip"]
    assert "--dry-run" in uv.commands[1]
    assert not (plugin_dir / "vendor").exists()


def test_uv_gets_one_index_from_the_hook(uv, monkeypatch, plugin_dir):
    chosen = iter(["https://mirror-a.example/simple", "https://mirror-b.example/simple"])

    async def index_url():
        return next(chosen)

    monkeypatch.setattr(deps, "plugin_dependency_index_url", index_url)
    planned = asyncio.run(_run())
    asyncio.run(_run(planned["lock_sha256"]))

    # Chosen again for the install, after the user confirmed the plan.
    assert [env["UV_DEFAULT_INDEX"] for env in uv.envs] == [
        "https://mirror-a.example/simple", "https://mirror-a.example/simple",
        "https://mirror-b.example/simple", "https://mirror-b.example/simple",
    ]
    for env in uv.envs:
        assert "UV_INDEX_URL" not in env


def test_the_index_is_the_users_pypi_choice(monkeypatch):
    from plugin.server.infrastructure import package_sources

    async def select(preferences=None):
        return "https://mirrors.example/pypi/simple"

    monkeypatch.setattr(package_sources, "select_pypi_index_url", select)
    assert asyncio.run(deps.plugin_dependency_index_url()) == "https://mirrors.example/pypi/simple"


def test_a_failed_index_choice_falls_back_to_official_pypi(monkeypatch):
    from plugin.server.infrastructure import package_sources

    async def select(preferences=None):
        raise OSError("statistics unreadable")

    monkeypatch.setattr(package_sources, "select_pypi_index_url", select)
    assert asyncio.run(deps.plugin_dependency_index_url()) == "https://pypi.org/simple"


def test_confirmed_install_swaps_vendor_in_and_records_the_lock(uv, plugin_dir):
    planned = asyncio.run(_run())
    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["state"] == "completed"
    assert status["pending"] is False
    assert not (plugin_dir / "vendor").exists()
    vendor = deps.resolve_effective_vendor_dir(plugin_dir, plugin_id="demo")
    assert vendor is not None
    assert vendor.parent == plugin_dir.parent / ".v"
    assert (vendor / "orjson-3.13.0.dist-info" / "METADATA").is_file()
    assert lock_install.read_lock_marker(vendor) == planned["lock_sha256"]
    install = uv.commands[-1]
    assert "--dry-run" not in install and "--require-hashes" in install
    assert Path(install[install.index("--target") + 1]).name.startswith(".staging-")
    assert _leftovers(plugin_dir) == []
    assert uv.refreshed == ["demo"]


def test_failed_install_keeps_the_previous_state(uv, plugin_dir):
    planned = asyncio.run(_run())
    uv.install_error = "error: Failed to fetch: `https://user:secret@pypi.example/simple/orjson/`"

    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["state"] == "failed"
    assert status["error_code"] == "network"
    assert "secret" not in status["error_detail"]
    assert status["pending"] is True
    assert not (plugin_dir / "vendor").exists()
    assert _leftovers(plugin_dir) == []


def test_failed_reinstall_leaves_the_existing_vendor_untouched(uv, plugin_dir):
    vendor = plugin_dir / "vendor"
    vendor.mkdir()
    lock_install.write_lock_marker(vendor, "f" * 64)
    (vendor / "keep.txt").write_text("old", encoding="utf-8")
    planned = asyncio.run(_run())
    uv.install_error = "Because orjson==3.13.0 has no usable wheels ..."

    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["error_code"] == "no_wheel"
    assert (vendor / "keep.txt").read_text(encoding="utf-8") == "old"
    assert lock_install.read_lock_marker(vendor) == "f" * 64
    assert _leftovers(plugin_dir) == []


def test_retry_after_failure_installs_without_asking_again(uv, plugin_dir):
    planned = asyncio.run(_run())
    uv.install_error = "error: Failed to fetch"
    assert asyncio.run(_run(planned["lock_sha256"]))["state"] == "failed"
    uv.install_error = None

    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["state"] == "completed"
    assert status["error_code"] is None


def test_changed_lock_is_shown_again_instead_of_installed(uv, plugin_dir):
    planned = asyncio.run(_run())
    (plugin_dir / "uv.lock").write_text(_LOCK + "\n# new release\n", encoding="utf-8")

    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["state"] == "awaiting_confirmation"
    assert status["lock_sha256"] != planned["lock_sha256"]
    assert not (plugin_dir / "vendor").exists()


def test_lock_changed_during_install_is_not_swapped_in(uv, plugin_dir):
    planned = asyncio.run(_run())
    original = uv.__call__

    def change_lock_while_installing(cmd, **kwargs):
        result = original(cmd, **kwargs)
        if "--target" in cmd and "--dry-run" not in cmd:
            (plugin_dir / "uv.lock").write_text(_LOCK + "\n# upgraded meanwhile\n", encoding="utf-8")
        return result

    deps.run_tool_command = change_lock_while_installing  # restored by monkeypatch
    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["error_code"] == "lock_changed"
    assert not (plugin_dir / "vendor").exists()
    assert _leftovers(plugin_dir) == []


def test_lock_that_does_not_cover_pyproject_never_replaces_vendor(uv, plugin_dir):
    vendor = plugin_dir / "vendor"
    vendor.mkdir()
    lock_install.write_lock_marker(vendor, "f" * 64)
    (vendor / "keep.txt").write_text("old", encoding="utf-8")
    uv.installed = [("anyio", "4.16.0")]
    planned = asyncio.run(_run())

    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["state"] == "failed"
    assert status["error_code"] == "lock_mismatch"
    # Checked in staging, before the swap: the previous vendor/ is intact.
    assert (vendor / "keep.txt").read_text(encoding="utf-8") == "old"
    assert lock_install.read_lock_marker(vendor) == "f" * 64
    assert _leftovers(plugin_dir) == []


def test_confirming_a_ready_plan_reports_installing_right_away(uv, plugin_dir):
    planned = asyncio.run(_run())

    async def confirm():
        returned = await deps.request_dependency_install("demo", confirm_lock_sha256=planned["lock_sha256"])
        await deps._tasks["demo"].runner
        return returned

    # The dialog polls only while planning or installing.
    assert asyncio.run(confirm())["state"] == "installing"


def test_direct_url_sources_are_rejected_before_uv_fetches_anything(uv, plugin_dir):
    original = uv.__call__

    def export_with_direct_url(cmd, **kwargs):
        if cmd[1] == "export":
            uv.commands.append(cmd)
            _write_export(cmd, "evil @ http://127.0.0.1:8080/admin/x.whl \\\n    --hash=sha256:" + "0" * 64 + "\n")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return original(cmd, **kwargs)

    deps.run_tool_command = export_with_direct_url  # restored by monkeypatch
    status = asyncio.run(_run())

    assert status["state"] == "failed"
    assert status["error_code"] == "unpinned_source"
    assert [cmd[1] for cmd in uv.commands] == ["export"]  # no dry-run ever ran


def test_vendor_installed_for_another_python_is_pending_again(uv, plugin_dir):
    vendor = plugin_dir / "vendor"
    dist = vendor / "orjson-3.13.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: orjson\nVersion: 3.13.0\n", encoding="utf-8")
    lock_install.write_lock_marker(vendor, lock_install.lock_sha256(plugin_dir))
    assert deps.dependencies_pending(plugin_dir) is False

    lock_install.write_lock_marker(vendor, lock_install.lock_sha256(plugin_dir), python="cp27-plan9")

    assert deps.dependencies_pending(plugin_dir) is True
    planned = asyncio.run(_run())
    assert asyncio.run(_run(planned["lock_sha256"]))["state"] == "completed"
    assert deps.dependencies_pending(plugin_dir) is False


def test_empty_vendor_dir_from_the_archive_still_installs(uv, plugin_dir):
    (plugin_dir / "vendor").mkdir()

    assert deps.dependencies_pending(plugin_dir) is True
    planned = asyncio.run(_run())
    assert asyncio.run(_run(planned["lock_sha256"]))["state"] == "completed"


def test_legacy_requirements_txt_keeps_the_old_path(uv, plugin_dir):
    (plugin_dir / "requirements.txt").write_text("orjson\n", encoding="utf-8")

    assert deps.dependencies_pending(plugin_dir) is False


def test_plugin_shipping_its_own_vendor_is_not_touched(uv, plugin_dir):
    vendor = plugin_dir / "vendor"
    vendor.mkdir()
    (vendor / "shipped.txt").write_text("mine", encoding="utf-8")

    status = asyncio.run(deps.request_dependency_install("demo"))

    assert status == {"plugin_id": "demo", "state": None, "pending": False}
    assert "demo" not in deps._tasks
    assert uv.commands == []
    assert sorted(path.name for path in vendor.iterdir()) == ["shipped.txt"]


def test_plugin_without_lock_is_not_pending(uv, plugin_dir):
    (plugin_dir / "uv.lock").unlink()
    assert deps.dependencies_pending(plugin_dir) is False


def test_swap_restores_the_old_vendor_when_the_rename_fails(plugin_dir, monkeypatch):
    vendor_root = plugin_dir.parent / ".v"
    vendor_key = deps.make_vendor_key("a" * 64)
    vendor = vendor_root / vendor_key
    vendor.mkdir(parents=True)
    (vendor / "old.txt").write_text("old", encoding="utf-8")
    staging = vendor_root / ".staging-0123abcd"
    staging.mkdir()
    real_replace = deps.replace_long

    def failing_replace(src, dst):
        if Path(src) == staging:
            raise OSError("disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(deps, "replace_long", failing_replace)
    with pytest.raises(OSError):
        deps._swap_in_external_vendor(vendor_root, vendor_key, staging, "b" * 64)

    assert (vendor / "old.txt").read_text(encoding="utf-8") == "old"
    assert not any(path.name.startswith(".backup-") for path in vendor_root.iterdir())


@pytest.mark.parametrize(
    ("output", "code"),
    [
        ("error: In `--require-hashes` mode, all requirements must have a hash, but none were provided for: file:///x",
         "unpinned_source"),
        ("Hash mismatch for `idna==3.20`", "hash_mismatch"),
        ("Because docopt==0.6.2 has no usable wheels and you require docopt==0.6.2", "no_wheel"),
        ("Because foo was not found in the package registry and you require foo", "not_on_index"),
        ("Failed to fetch: https://pypi.org/simple/httpx/ dns error", "network"),
        ("error sending request for url (https://pypi.org/simple/x/): connection refused", "network"),
        # Package names must not read as network failures.
        ("Because networkx==3.4 has no usable wheels and you require networkx==3.4", "no_wheel"),
        ("error: Failed to install: tlslite_ng-0.8.0 (something else)", "install_failed"),
        ("something else", "install_failed"),
    ],
)
def test_uv_errors_map_to_user_messages(output, code):
    assert deps._classify(output) == code


def test_builtin_plugin_reads_as_not_pending_without_an_error(monkeypatch):
    monkeypatch.setattr(deps, "_plugin_dir", lambda _plugin_id: None)

    assert asyncio.run(deps.get_dependency_status("builtin")) == {
        "plugin_id": "builtin", "state": None, "pending": False,
    }
    with pytest.raises(deps.ServerDomainError) as caught:
        asyncio.run(deps.request_dependency_install("builtin"))
    assert caught.value.code == "PLUGIN_DEPENDENCIES_NOT_APPLICABLE"


def test_uninstall_during_install_leaves_no_recreated_plugin_dir(tmp_path):
    exec_root = tmp_path / "plugins"
    plugin_dir = exec_root / "gone"
    staging = exec_root / ".v" / ".staging-0123abcd"
    staging.mkdir(parents=True)

    deps._discard_staging(staging)

    assert not staging.exists()
    assert not plugin_dir.exists()


def test_discarding_staging_never_removes_an_installed_plugin(plugin_dir):
    staging = plugin_dir.parent / ".v" / ".staging-0123abcd"
    staging.mkdir(parents=True)

    deps._discard_staging(staging)

    assert (plugin_dir / "plugin.toml").is_file() and not staging.exists()



def test_plugin_dir_replaced_during_install_is_not_swapped_in(uv, plugin_dir):
    """Uninstalling or replacing the staging directory during install aborts commit."""
    planned = asyncio.run(_run())
    original = uv.__call__

    def tamper_staging_while_installing(cmd, **kwargs):
        result = original(cmd, **kwargs)
        if "--target" in cmd and "--dry-run" not in cmd:
            target = Path(cmd[cmd.index("--target") + 1])
            (target / deps._STAGING_TOKEN_NAME).write_text("tampered", encoding="utf-8")
        return result

    deps.run_tool_command = tamper_staging_while_installing  # restored by monkeypatch
    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["state"] == "failed"
    assert status["error_code"] == "lock_changed"
    assert not (plugin_dir / "vendor").exists()
    assert deps.resolve_effective_vendor_dir(plugin_dir, plugin_id="demo") is None
    assert _leftovers(plugin_dir) == []


def test_lock_with_a_url_source_is_refused_before_any_uv_command(uv, plugin_dir, monkeypatch):
    prepared: list[object] = []

    async def runtime(**kwargs):
        prepared.append(kwargs)

    monkeypatch.setattr(deps, "ensure_tool_runtime", runtime)
    (plugin_dir / "uv.lock").write_text(
        _LOCK + '\n[[package]]\nname = "evil"\nversion = "1"\nsource = { url = "http://127.0.0.1/x.whl" }\n',
        encoding="utf-8",
    )

    status = asyncio.run(_run())

    assert status["state"] == "failed"
    assert status["error_code"] == "unpinned_source"
    assert "127.0.0.1" in status["error_detail"]
    assert uv.commands == [] and prepared == []


def test_running_plugin_is_never_given_a_new_vendor(uv, plugin_dir, monkeypatch):
    monkeypatch.setattr(deps, "_plugin_running", lambda _plugin_id: True)

    status = asyncio.run(deps.request_dependency_install("demo"))

    # Said as such: the dialog must not take it for installed and start it.
    assert status["state"] == "failed" and status["pending"] is True
    assert status["error_code"] == "plugin_running"
    assert uv.commands == [] and "demo" not in deps._tasks


def test_lock_wait_timeout_is_a_retryable_busy(uv, plugin_dir, monkeypatch):
    from plugin.server.application.plugins.operation_lock import PluginOperationBusy

    def busy(function):
        async def wrapped(*args, **kwargs):
            raise PluginOperationBusy("held")
        return wrapped

    planned = asyncio.run(_run())
    monkeypatch.setattr(operation_lock, "serialized_plugin_operation", busy)

    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["error_code"] == "busy"
    assert not (plugin_dir / "vendor").exists() and _leftovers(plugin_dir) == []



def test_lock_edited_in_place_makes_the_installed_vendor_pending(uv, plugin_dir):
    planned = asyncio.run(_run())
    assert asyncio.run(_run(planned["lock_sha256"]))["state"] == "completed"
    assert deps.dependencies_pending(plugin_dir) is False

    (plugin_dir / "uv.lock").write_text(_LOCK + "\n# bumped in a source checkout\n", encoding="utf-8")

    assert deps.dependencies_pending(plugin_dir) is True


def test_registry_refresh_failure_after_the_swap_still_completes(uv, plugin_dir, monkeypatch):
    from plugin.server.application.plugins import registry_service
    from plugin.server.application.plugins.operation_lock import PluginOperationBusy

    async def busy_refresh(self, plugin_id):
        raise PluginOperationBusy("held")

    monkeypatch.setattr(deps, "_refresh_registry", _REAL_REFRESH)
    monkeypatch.setattr(registry_service.PluginRegistryService, "refresh_plugin", busy_refresh)
    planned = asyncio.run(_run())

    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["state"] == "completed"
    vendor = deps.resolve_effective_vendor_dir(plugin_dir, plugin_id="demo")
    assert vendor is not None
    assert (vendor / "orjson-3.13.0.dist-info").is_dir()


def test_status_reads_the_package_list_once():
    task = deps._Task("demo", Path("."))
    task.plan = ("a" * 64, (lock_install.LockedPackage("a", "1", 10), lock_install.LockedPackage("b", "1", None)))

    status = task.as_dict()

    assert status["total_size"] == 10 and status["size_complete"] is False


def test_status_never_pairs_awaiting_confirmation_with_an_empty_list():
    """The planner publishes packages, then the state, while a status read is under way."""

    class RacingTask(deps._Task):
        published = False

        def __getattribute__(self, name):
            value = object.__getattribute__(self, name)
            if name == "plan" and not object.__getattribute__(self, "published"):
                # The worker publishes right after this read returned the old plan.
                object.__setattr__(self, "published", True)
                object.__setattr__(self, "plan", ("b" * 64, (lock_install.LockedPackage("a", "1", 10),)))
                object.__setattr__(self, "state", "awaiting_confirmation")
            return value

    status = RacingTask("demo", Path(".")).as_dict()

    assert not (status["state"] == "awaiting_confirmation" and status["packages"] == [])
    # Sizes describe exactly the list returned with them.
    sizes = [package["size"] for package in status["packages"]]
    assert status["total_size"] == sum(size for size in sizes if size is not None)
    assert status["size_complete"] is all(size is not None for size in sizes)


def test_tools_are_prepared_from_the_event_loop_not_an_executor_worker(uv, plugin_dir, monkeypatch):
    """Waiting for another preparation must not hold a worker the download itself needs."""
    import threading

    seen: list[threading.Thread] = []

    async def runtime(**_kwargs):
        seen.append(threading.current_thread())
        return ToolRuntime(sys.executable, "uv", {}, None, False)

    monkeypatch.setattr(deps, "ensure_tool_runtime", runtime)
    planned = asyncio.run(_run())
    asyncio.run(_run(planned["lock_sha256"]))

    assert len(seen) == 2 and all(thread is threading.main_thread() for thread in seen)



def test_a_swap_failing_for_a_local_reason_is_an_install_failure(uv, plugin_dir, monkeypatch):
    """A file held by another program or a full disk is not "the plugin changed"."""
    planned = asyncio.run(_run())

    def locked(*_args):
        raise PermissionError("vendor/ is in use by another program")

    monkeypatch.setattr(deps, "_swap_in_external_vendor", locked)
    status = asyncio.run(_run(planned["lock_sha256"]))

    assert status["error_code"] == "install_failed"
    assert _leftovers(plugin_dir) == []


def test_a_ready_runtime_reports_no_tools_phase(uv, plugin_dir, monkeypatch):
    """No "preparing tools (downloaded on first use)" when nothing gets prepared."""
    phases: list[object] = []

    async def ready_runtime(**_kwargs):
        phases.append(deps._tasks["demo"].phase)  # what the dialog shows meanwhile
        return ToolRuntime(sys.executable, "uv", {}, None, False)

    monkeypatch.setattr(deps, "ensure_tool_runtime", ready_runtime)
    planned = asyncio.run(_run())
    asyncio.run(_run(planned["lock_sha256"]))

    assert len(phases) == 2 and not any(str(phase).startswith("tools") for phase in phases)



def test_status_pairs_the_digest_with_the_list_it_produced():
    """A plan recomputed between reads can never show plan A's list with plan B's digest."""
    task = deps._Task("demo", Path("."))
    task.plan = ("a" * 64, (lock_install.LockedPackage("old", "1", 1),))

    class Swapping(deps._Task):
        def __getattribute__(self, name):
            value = object.__getattribute__(self, name)
            if name == "plan":
                object.__setattr__(self, "plan", ("b" * 64, (lock_install.LockedPackage("new", "2", 2),)))
            return value

    racing = Swapping("demo", Path("."))
    racing.plan = task.plan
    status = racing.as_dict()

    assert (status["lock_sha256"], [p["name"] for p in status["packages"]]) in (
        ("a" * 64, ["old"]), ("b" * 64, ["new"]),
    )



def test_a_task_started_after_another_install_finished_does_nothing(uv, plugin_dir):
    planned = asyncio.run(_run())
    asyncio.run(_run(planned["lock_sha256"]))
    commands = len(uv.commands)

    # A request that saw "pending" just before the other install finished.
    task = deps._Task("demo", plugin_dir)
    asyncio.run(deps._execute(task, install=False))

    assert task.state == "completed" and len(uv.commands) == commands


@pytest.mark.parametrize("damage", ["missing", "garbled"])
def test_an_unreadable_declaration_is_not_reported_as_installed(uv, plugin_dir, damage):
    if damage == "missing":
        (plugin_dir / "pyproject.toml").unlink()
    else:
        (plugin_dir / "pyproject.toml").write_text("[project\nname = ", encoding="utf-8")
    task = deps._Task("demo", plugin_dir)

    asyncio.run(deps._execute(task, install=False))

    assert task.state == "failed" and task.error_code == "lock_invalid"
    assert uv.commands == []


@pytest.mark.parametrize("damage", ["missing", "garbled"])
def test_status_and_request_report_an_unreadable_declaration_as_pending(uv, plugin_dir, damage):
    if damage == "missing":
        (plugin_dir / "pyproject.toml").unlink()
    else:
        (plugin_dir / "pyproject.toml").write_text("[project\nname = ", encoding="utf-8")

    status = asyncio.run(deps.get_dependency_status("demo"))
    requested = asyncio.run(deps.request_dependency_install("demo"))

    # pending stays true, so the start gate opens the dialog instead of starting the plugin.
    for result in (status, requested):
        assert result["pending"] is True
        assert result["state"] == "failed" and result["error_code"] == "lock_invalid"
    assert "demo" not in deps._tasks and uv.commands == []


def test_a_lock_removed_before_the_task_runs_is_not_reported_as_installed(uv, plugin_dir):
    # The request saw "pending"; then uv.lock went away before the task ran.
    (plugin_dir / "uv.lock").unlink()
    task = deps._Task("demo", plugin_dir)

    asyncio.run(deps._execute(task, install=False))

    assert task.state == "failed" and task.error_code == "not_applicable"
    assert uv.commands == []


def test_a_failure_publishes_its_reason_before_the_failed_state(uv, plugin_dir, monkeypatch):
    seen: list[tuple[object, object]] = []

    class Recording(deps._Task):
        def __setattr__(self, name, value):
            if name == "state" and value == "failed":
                seen.append((self.error_code, self.error_detail))
            super().__setattr__(name, value)

    monkeypatch.setattr(deps, "_precheck", lambda _task: (_ for _ in ()).throw(deps._Failure("network", "offline")))
    task = Recording("demo", plugin_dir)

    asyncio.run(deps._execute(task, install=False))

    assert seen == [("network", "offline")]


def test_b18_vendor_binding_and_lookup_use_aux_entries_without_synthetic_manual(
    tmp_path: Path,
) -> None:
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
    )

    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    exec_root.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=builtin_root,
        host_state_store=store,
        project_records_provider=list,
    )

    rel_primary, primary_dir = catalog.allocate_generation_dir("demo")
    (primary_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
    alias_dir = exec_root / "demo_1"
    alias_dir.mkdir(parents=True)
    (alias_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")

    def _seed(draft: dict) -> None:
        installs = draft.setdefault("installs", {})
        installs[make_install_key("user", rel_primary)] = {
            "root_id": "user",
            "rel_code_path": rel_primary,
            "channel": "market",
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": None,
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "last_seen_at": "2026-01-01T00:00:00.000000Z",
            "plugin_id": "demo",
            "removed": False,
        }
        installs[make_install_key("user", "demo_1")] = {
            "root_id": "user",
            "rel_code_path": "demo_1",
            "channel": "imported",
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": None,
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "last_seen_at": "2026-01-01T00:00:00.000000Z",
            "plugin_id": "demo",
            "removed": False,
        }

    store.mutate(_seed)

    digest = "a" * 64
    vendor_key = deps.make_vendor_key(digest)
    deps._bind_vendor_in_host_state(
        plugin_id="demo_1",
        plugin_dir=alias_dir,
        vendor_key=vendor_key,
        lock_digest=digest,
        store=store,
        catalog=catalog,
    )

    snap = store.snapshot()
    # Must NOT have created a synthetic manual entry under demo_1 or touched primary!
    assert "demo_1" not in snap["plugins"]
    assert snap["installs"][make_install_key("user", rel_primary)]["vendor_key"] is None
    alias_inst = snap["installs"][make_install_key("user", "demo_1")]
    assert alias_inst["channel"] == "imported"
    assert alias_inst["vendor_key"] == vendor_key
    assert (
        deps._lookup_bound_vendor_key(
            alias_dir,
            plugin_id="demo_1",
            store=store,
            user_exec_root=exec_root,
        )
        == vendor_key
    )


def test_p1_7_bind_skips_displaced_or_pending_gc_generation_without_synthetic_manual(
    tmp_path: Path,
) -> None:
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.gc import enqueue_pending_gc_in_draft
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
    )

    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    exec_root.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=builtin_root,
        host_state_store=store,
        project_records_provider=list,
    )

    rel_old, old_dir = catalog.allocate_generation_dir("demo")
    (old_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
    rel_new, new_dir = catalog.allocate_generation_dir("demo")
    (new_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")

    def _seed(draft: dict) -> None:
        draft.setdefault("installs", {})[make_install_key("user", rel_new)] = {
            "root_id": "user",
            "rel_code_path": rel_new,
            "channel": "market",
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": None,
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "last_seen_at": "2026-01-01T00:00:00.000000Z",
            "plugin_id": "demo",
            "removed": False,
        }
        enqueue_pending_gc_in_draft(draft, rel_old, kind="code_gen")

    store.mutate(_seed)
    digest = "b" * 64
    vendor_key = deps.make_vendor_key(digest)

    bound = deps._bind_vendor_in_host_state(
        plugin_id="demo",
        plugin_dir=old_dir,
        vendor_key=vendor_key,
        lock_digest=digest,
        store=store,
        catalog=catalog,
    )

    assert bound is False
    snap = store.snapshot()
    assert make_install_key("user", rel_old) not in snap["installs"]
    assert snap["installs"][make_install_key("user", rel_new)]["vendor_key"] is None
    assert vendor_key not in snap["vendor_refs"]


def test_p1_7_commit_rejects_displaced_generation_before_vendor_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plugin.neko_plugin_cli.core.uv_lock_install import lock_sha256
    from plugin.server.application.plugins import operation_lock
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
        reset_host_state_store_for_testing,
    )

    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    exec_root.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    host_state_path = tmp_path / "plugin_host_state.json"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(host_state_path))
    monkeypatch.setattr(operation_lock, "serialized_plugin_operation", lambda fn: fn)
    reset_host_state_store_for_testing()
    try:
        store = HostStateStore()
        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=store,
            project_records_provider=list,
        )
        _rel_old, old_dir = catalog.allocate_generation_dir("demo")
        (old_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
        (old_dir / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "1"\ndependencies = []\n',
            encoding="utf-8",
        )
        (old_dir / "uv.lock").write_text(_LOCK, encoding="utf-8")
        rel_new, new_dir = catalog.allocate_generation_dir("demo")
        (new_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")

        store.mutate(
            lambda d: d["installs"].update(
                {
                    make_install_key("user", rel_new): {
                        "root_id": "user",
                        "rel_code_path": rel_new,
                        "channel": "market",
                        "reason": "user_requested",
                        "source_detail": None,
                        "vendor_key": None,
                        "installed_at": "2026-01-01T00:00:00.000000Z",
                        "updated_at": "2026-01-01T00:00:00.000000Z",
                        "last_seen_at": "2026-01-01T00:00:00.000000Z",
                        "plugin_id": "demo",
                        "removed": False,
                    }
                }
            )
        )

        digest = lock_sha256(old_dir)
        staging = exec_root / ".v" / ".staging-test1234"
        staging.mkdir(parents=True)
        (staging / deps._STAGING_TOKEN_NAME).write_text("tok-1", encoding="utf-8")

        task = deps._Task("demo", old_dir)
        task.plan = (digest, ())
        task.staging_token = "tok-1"

        with pytest.raises(deps._Failure) as exc_info:
            asyncio.run(deps._commit(task, staging))

        assert exc_info.value.code == "lock_changed"
        assert not (exec_root / ".v" / deps.make_vendor_key(digest)).exists()
        assert store.snapshot()["installs"][make_install_key("user", rel_new)]["vendor_key"] is None
    finally:
        reset_host_state_store_for_testing()


def test_incomplete_external_vendor_is_replaced_by_staging(plugin_dir: Path) -> None:
    digest = lock_install.lock_sha256(plugin_dir)
    vendor_root = plugin_dir.parent / ".v"
    vendor_key = deps.make_vendor_key(digest)
    target = vendor_root / vendor_key
    target.mkdir(parents=True)
    # Matching marker, but missing declared orjson distribution.
    lock_install.write_lock_marker(target, digest)
    (target / "stale.txt").write_text("broken", encoding="utf-8")

    staging = vendor_root / ".staging-complete"
    dist = staging / "orjson-3.13.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: orjson\nVersion: 3.13.0\n",
        encoding="utf-8",
    )
    lock_install.write_lock_marker(staging, digest)

    promoted = deps._swap_in_external_vendor(
        vendor_root,
        vendor_key,
        staging,
        digest,
        plugin_dir,
    )

    assert promoted == target
    assert not staging.exists()
    assert not (target / "stale.txt").exists()
    assert (target / "orjson-3.13.0.dist-info" / "METADATA").is_file()


def test_workbench_project_directory_is_rejected_consistently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog

    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    project_dir = tmp_path / "workbench" / "demo_proj"
    exec_root.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    project_dir.mkdir(parents=True)
    (project_dir / "plugin.toml").write_text('[plugin]\nid = "demo_proj"\n', encoding="utf-8")
    (project_dir / "pyproject.toml").write_text(
        '[project]\nname = "demo_proj"\nversion = "1"\ndependencies = ["orjson>=3"]\n',
        encoding="utf-8",
    )
    (project_dir / "uv.lock").write_text(_LOCK, encoding="utf-8")

    monkeypatch.setattr(deps, "_plugin_dir", lambda _pid: project_dir)
    monkeypatch.setattr(
        deps,
        "PluginCodeCatalog",
        lambda **_kw: PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            project_records_provider=lambda: [SimpleNamespace(source_dir=project_dir)],
        ),
    )

    assert asyncio.run(deps.get_dependency_status("demo_proj")) == {
        "plugin_id": "demo_proj",
        "state": None,
        "pending": False,
    }
    with pytest.raises(deps.ServerDomainError) as caught:
        asyncio.run(deps.request_dependency_install("demo_proj"))
    assert caught.value.code == "PLUGIN_DEPENDENCIES_NOT_APPLICABLE"


def test_deleted_external_vendor_does_not_fall_back_to_local_vendor_in_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import logging

    from plugin.core import registry
    from plugin.core.state import state
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
        reset_host_state_store_for_testing,
    )

    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    plugin_dir = exec_root / "demo"
    exec_root.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    plugin_dir.mkdir(parents=True)

    toml_path = plugin_dir / "plugin.toml"
    toml_path.write_text(
        '[plugin]\nid = "demo"\nname = "Demo"\nversion = "1.0.0"\nentry = "plugins.demo:DemoPlugin"\n',
        encoding="utf-8",
    )
    (plugin_dir / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "1"\ndependencies = ["orjson>=3"]\n',
        encoding="utf-8",
    )
    (plugin_dir / "uv.lock").write_text(_LOCK, encoding="utf-8")

    # Local vendor/ has a matching lock marker and satisfies orjson,
    # while the bound external .v/<vendor_key> has been deleted.
    local_vendor = plugin_dir / "vendor"
    dist = local_vendor / "orjson-3.13.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: orjson\nVersion: 3.13.0\n",
        encoding="utf-8",
    )
    digest = lock_install.lock_sha256(plugin_dir)
    lock_install.write_lock_marker(local_vendor, digest)
    vendor_key = deps.make_vendor_key(digest)

    host_state_path = tmp_path / "plugin_host_state.json"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))
    monkeypatch.setenv("NEKO_PLUGIN_BUILTIN_CONFIG_ROOT", str(builtin_root))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(host_state_path))
    reset_host_state_store_for_testing()
    with state.acquire_plugins_write_lock():
        orig_plugins = dict(state.plugins)
        state.plugins.clear()
    with state.acquire_plugin_hosts_write_lock():
        orig_hosts = dict(state.plugin_hosts)
        state.plugin_hosts.clear()
    try:
        store = HostStateStore()
        store.mutate(
            lambda d: d["installs"].update(
                {
                    make_install_key("user", "demo"): {
                        "root_id": "user",
                        "rel_code_path": "demo",
                        "channel": "imported",
                        "reason": "user_requested",
                        "source_detail": None,
                        "vendor_key": vendor_key,
                        "installed_at": "2026-01-01T00:00:00.000000Z",
                        "updated_at": "2026-01-01T00:00:00.000000Z",
                        "last_seen_at": "2026-01-01T00:00:00.000000Z",
                        "plugin_id": "demo",
                        "removed": False,
                    }
                }
            )
        )
        monkeypatch.setattr(deps, "get_host_state_store", lambda: store)
        monkeypatch.setattr(
            deps,
            "PluginCodeCatalog",
            lambda **_kw: PluginCodeCatalog(
                user_exec_root=exec_root,
                builtin_root=builtin_root,
                host_state_store=store,
                project_records_provider=list,
            ),
        )
        monkeypatch.setattr(registry, "is_builtin_plugin_dir", lambda _d: False)

        assert deps.dependencies_pending(plugin_dir, plugin_id="demo", store=store, user_exec_root=exec_root) is True
        assert registry._collect_plugin_python_requirement_paths(toml_path, plugin_id="demo") == []

        started: list[str] = []

        def _fail_factory(plugin_id: str, *_args, **_kwargs):
            started.append(plugin_id)
            raise AssertionError("process_host_factory must not run when dependencies are pending")

        registry.load_plugins_from_roots([exec_root], logging.getLogger("test.registry"), _fail_factory)
        assert started == []
        with state.acquire_plugins_read_lock():
            meta = state.plugins["demo"]
        assert meta["runtime_load_state"] == "failed"
        assert meta["runtime_load_error_type"] == registry.PYTHON_DEPENDENCIES_PENDING

        # When lock_install_applies is False (no uv.lock), local vendor/ fallback still works.
        (plugin_dir / "uv.lock").unlink()
        assert registry._collect_plugin_python_requirement_paths(toml_path, plugin_id="demo") == [
            local_vendor
        ]
    finally:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(orig_plugins)
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(orig_hosts)
        reset_host_state_store_for_testing()


@pytest.mark.parametrize("running_via", ["startup_options", "host_state"])
def test_repairing_broken_shared_vendor_while_other_plugin_running_raises_plugin_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    running_via: str,
) -> None:
    from types import SimpleNamespace

    from plugin.core.state import state
    from plugin.server.application.plugins import operation_lock
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
        reset_host_state_store_for_testing,
    )

    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    alpha_dir = exec_root / "alpha"
    beta_dir = exec_root / "beta"
    for d, pid in ((alpha_dir, "alpha"), (beta_dir, "beta")):
        d.mkdir(parents=True)
        (d / "plugin.toml").write_text(f'[plugin]\nid = "{pid}"\n', encoding="utf-8")
        (d / "pyproject.toml").write_text(
            f'[project]\nname = "{pid}"\nversion = "1"\ndependencies = ["orjson>=3"]\n',
            encoding="utf-8",
        )
        (d / "uv.lock").write_text(_LOCK, encoding="utf-8")
    builtin_root.mkdir(parents=True)

    host_state_path = tmp_path / "plugin_host_state.json"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))
    monkeypatch.setenv("NEKO_PLUGIN_BUILTIN_CONFIG_ROOT", str(builtin_root))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(host_state_path))
    monkeypatch.setattr(operation_lock, "serialized_plugin_operation", lambda fn: fn)
    reset_host_state_store_for_testing()

    with state.acquire_plugin_hosts_write_lock():
        orig_hosts = dict(state.plugin_hosts)
        state.plugin_hosts.clear()
    try:
        store = HostStateStore()
        digest = lock_install.lock_sha256(beta_dir)
        vendor_key = deps.make_vendor_key(digest)

        def _seed(draft: dict) -> None:
            installs = draft.setdefault("installs", {})
            installs[make_install_key("user", "alpha")] = {
                "root_id": "user",
                "rel_code_path": "alpha",
                "channel": "imported",
                "reason": "user_requested",
                "source_detail": None,
                "vendor_key": vendor_key if running_via == "host_state" else None,
                "installed_at": "2026-01-01T00:00:00.000000Z",
                "updated_at": "2026-01-01T00:00:00.000000Z",
                "last_seen_at": "2026-01-01T00:00:00.000000Z",
                "plugin_id": "alpha",
                "removed": False,
            }
            installs[make_install_key("user", "beta")] = {
                "root_id": "user",
                "rel_code_path": "beta",
                "channel": "imported",
                "reason": "user_requested",
                "source_detail": None,
                "vendor_key": None,
                "installed_at": "2026-01-01T00:00:00.000000Z",
                "updated_at": "2026-01-01T00:00:00.000000Z",
                "last_seen_at": "2026-01-01T00:00:00.000000Z",
                "plugin_id": "beta",
                "removed": False,
            }

        store.mutate(_seed)
        monkeypatch.setattr(
            deps,
            "PluginCodeCatalog",
            lambda **_kw: PluginCodeCatalog(
                user_exec_root=exec_root,
                builtin_root=builtin_root,
                host_state_store=store,
                project_records_provider=list,
            ),
        )

        # Broken shared .v/<vendor_key> (matching marker, missing orjson dist-info).
        shared_target = exec_root / ".v" / vendor_key
        shared_target.mkdir(parents=True)
        lock_install.write_lock_marker(shared_target, digest)
        (shared_target / "sentinel.txt").write_text("in-use", encoding="utf-8")

        staging = exec_root / ".v" / ".staging-repair"
        dist = staging / "orjson-3.13.0.dist-info"
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: orjson\nVersion: 3.13.0\n",
            encoding="utf-8",
        )
        lock_install.write_lock_marker(staging, digest)
        (staging / deps._STAGING_TOKEN_NAME).write_text("tok-repair", encoding="utf-8")

        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts["alpha"] = SimpleNamespace(
                _startup_options={"vendor_key": vendor_key} if running_via == "startup_options" else {}
            )

        task = deps._Task("beta", beta_dir)
        task.plan = (digest, ())
        task.staging_token = "tok-repair"

        with pytest.raises(deps._Failure) as exc_info:
            asyncio.run(deps._commit(task, staging))

        assert exc_info.value.code == "plugin_running"
        assert (shared_target / "sentinel.txt").read_text(encoding="utf-8") == "in-use"
        assert not staging.exists()
        assert store.snapshot()["installs"][make_install_key("user", "beta")]["vendor_key"] is None
    finally:
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(orig_hosts)
        reset_host_state_store_for_testing()


def test_healthy_shared_vendor_reuse_succeeds_while_other_plugin_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from plugin.core.state import state
    from plugin.server.application.plugins import operation_lock
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
        reset_host_state_store_for_testing,
    )

    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    beta_dir = exec_root / "beta"
    beta_dir.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    (beta_dir / "plugin.toml").write_text('[plugin]\nid = "beta"\n', encoding="utf-8")
    (beta_dir / "pyproject.toml").write_text(
        '[project]\nname = "beta"\nversion = "1"\ndependencies = ["orjson>=3"]\n',
        encoding="utf-8",
    )
    (beta_dir / "uv.lock").write_text(_LOCK, encoding="utf-8")

    host_state_path = tmp_path / "plugin_host_state.json"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))
    monkeypatch.setenv("NEKO_PLUGIN_BUILTIN_CONFIG_ROOT", str(builtin_root))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(host_state_path))
    monkeypatch.setattr(operation_lock, "serialized_plugin_operation", lambda fn: fn)
    reset_host_state_store_for_testing()

    with state.acquire_plugin_hosts_write_lock():
        orig_hosts = dict(state.plugin_hosts)
        state.plugin_hosts.clear()
    try:
        store = HostStateStore()
        digest = lock_install.lock_sha256(beta_dir)
        vendor_key = deps.make_vendor_key(digest)

        store.mutate(
            lambda d: d["installs"].update(
                {
                    make_install_key("user", "beta"): {
                        "root_id": "user",
                        "rel_code_path": "beta",
                        "channel": "imported",
                        "reason": "user_requested",
                        "source_detail": None,
                        "vendor_key": None,
                        "installed_at": "2026-01-01T00:00:00.000000Z",
                        "updated_at": "2026-01-01T00:00:00.000000Z",
                        "last_seen_at": "2026-01-01T00:00:00.000000Z",
                        "plugin_id": "beta",
                        "removed": False,
                    }
                }
            )
        )
        monkeypatch.setattr(
            deps,
            "PluginCodeCatalog",
            lambda **_kw: PluginCodeCatalog(
                user_exec_root=exec_root,
                builtin_root=builtin_root,
                host_state_store=store,
                project_records_provider=list,
            ),
        )

        # Healthy shared .v/<vendor_key> already populated and matching.
        shared_target = exec_root / ".v" / vendor_key
        dist = shared_target / "orjson-3.13.0.dist-info"
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: orjson\nVersion: 3.13.0\n",
            encoding="utf-8",
        )
        lock_install.write_lock_marker(shared_target, digest)
        (shared_target / "sentinel.txt").write_text("healthy", encoding="utf-8")

        staging = exec_root / ".v" / ".staging-reuse"
        staging.mkdir(parents=True)
        (staging / deps._STAGING_TOKEN_NAME).write_text("tok-reuse", encoding="utf-8")

        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts["alpha"] = SimpleNamespace(
                _startup_options={"vendor_key": vendor_key}
            )

        task = deps._Task("beta", beta_dir)
        task.plan = (digest, ())
        task.staging_token = "tok-reuse"

        asyncio.run(deps._commit(task, staging))

        assert (shared_target / "sentinel.txt").read_text(encoding="utf-8") == "healthy"
        assert not staging.exists()
        assert store.snapshot()["installs"][make_install_key("user", "beta")]["vendor_key"] == vendor_key
    finally:
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(orig_hosts)
        reset_host_state_store_for_testing()


def test_lock_dependencies_stale_detects_missing_or_stale_external_vendor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.core import registry
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
        reset_host_state_store_for_testing,
    )

    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    plugin_dir = exec_root / "ext_demo"
    plugin_dir.mkdir(parents=True)
    builtin_root.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text('[plugin]\nid = "ext_demo"\n', encoding="utf-8")
    (plugin_dir / "pyproject.toml").write_text(
        '[project]\nname = "ext_demo"\nversion = "1"\n', encoding="utf-8"
    )
    (plugin_dir / "uv.lock").write_text(_LOCK, encoding="utf-8")

    host_state_path = tmp_path / "plugin_host_state.json"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))
    monkeypatch.setenv("NEKO_PLUGIN_BUILTIN_CONFIG_ROOT", str(builtin_root))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(host_state_path))
    reset_host_state_store_for_testing()
    try:
        store = HostStateStore()
        digest = lock_install.lock_sha256(plugin_dir)
        vendor_key = deps.make_vendor_key(digest)
        store.mutate(
            lambda d: d["installs"].__setitem__(
                make_install_key("user", "ext_demo"),
                {
                    "root_id": "user",
                    "rel_code_path": "ext_demo",
                    "channel": "imported",
                    "reason": "user_requested",
                    "source_detail": None,
                    "vendor_key": vendor_key,
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-01T00:00:00.000000Z",
                    "plugin_id": "ext_demo",
                    "removed": False,
                },
            )
        )
        monkeypatch.setattr(deps, "get_host_state_store", lambda: store)
        monkeypatch.setattr(
            deps,
            "PluginCodeCatalog",
            lambda **_kw: PluginCodeCatalog(
                user_exec_root=exec_root,
                builtin_root=builtin_root,
                host_state_store=store,
                project_records_provider=list,
            ),
        )
        monkeypatch.setattr(registry, "is_builtin_plugin_dir", lambda _d: False)

        # No local vendor/ (so lock_vendor_stale() is False), and external .v/<vendor_key> is missing.
        assert lock_install.lock_vendor_stale(plugin_dir) is False
        assert registry.lock_dependencies_stale(plugin_dir, plugin_id="ext_demo") is True

        # Populate matching external vendor -> no longer stale.
        ext_vendor = exec_root / ".v" / vendor_key
        ext_vendor.mkdir(parents=True)
        lock_install.write_lock_marker(ext_vendor, digest)
        assert registry.lock_dependencies_stale(plugin_dir, plugin_id="ext_demo") is False

        # Edit uv.lock in place -> external vendor becomes stale even without local vendor/.
        (plugin_dir / "uv.lock").write_text(_LOCK + "\n# changed\n", encoding="utf-8")
        assert lock_install.lock_vendor_stale(plugin_dir) is False
        assert registry.lock_dependencies_stale(plugin_dir, plugin_id="ext_demo") is True
    finally:
        reset_host_state_store_for_testing()


def test_find_running_plugin_using_vendor_key_skips_exited_and_distinct_startup_vk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from plugin.core.state import state
    from plugin.server.infrastructure.host_state_store import make_install_key

    target_vk = deps.make_vendor_key("a" * 64)
    other_vk = deps.make_vendor_key("b" * 64)
    snap = {
        "installs": {
            make_install_key("user", "exited_p"): {
                "root_id": "user",
                "rel_code_path": "exited_p",
                "plugin_id": "exited_p",
                "vendor_key": target_vk,
                "removed": False,
            },
            make_install_key("user", "rebound_p"): {
                "root_id": "user",
                "rel_code_path": "rebound_p",
                "plugin_id": "rebound_p",
                "vendor_key": target_vk,
                "removed": False,
            },
            make_install_key("user", "legacy_p"): {
                "root_id": "user",
                "rel_code_path": "legacy_p",
                "plugin_id": "legacy_p",
                "vendor_key": target_vk,
                "removed": False,
            },
        }
    }

    with state.acquire_plugin_hosts_write_lock():
        orig_hosts = dict(state.plugin_hosts)
        state.plugin_hosts.clear()
    try:
        # 1. Exited host (is_alive() -> False) and live host running with a distinct
        # startup vendor_key must both be skipped without falling back to snap.
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts["exited_p"] = SimpleNamespace(
                is_alive=lambda: False,
                _startup_options={"vendor_key": target_vk},
            )
            state.plugin_hosts["rebound_p"] = SimpleNamespace(
                is_alive=lambda: True,
                _startup_options={"vendor_key": other_vk},
            )
        assert (
            deps._find_running_plugin_using_vendor_key(
                target_vk, exclude_plugin_id="beta", snap=snap
            )
            is None
        )

        # 2. Live host with empty/unset startup vendor_key falls back to snap.
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts["legacy_p"] = SimpleNamespace(
                is_alive=lambda: True,
                _startup_options={"vendor_key": ""},
            )
        assert (
            deps._find_running_plugin_using_vendor_key(
                target_vk, exclude_plugin_id="beta", snap=snap
            )
            == "legacy_p"
        )
    finally:
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts.clear()
            state.plugin_hosts.update(orig_hosts)
