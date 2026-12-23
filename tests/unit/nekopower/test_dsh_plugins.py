"""Adding, removing and switching the plugins of dsh (``nekopower.dsh.plugins``), with a stand-in for dsh.

The stand-in (``fake_dsh_plugins.py``) is a real process that writes what the
real dsh was seen to write; ``test_dsh_plugins_real.py`` does the same with
the real one. Nothing is fetched from the network.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest

from config import nekopower_settings
from nekopower.dsh import plugins as plugins_module
from nekopower.dsh import pnpm, profile
from nekopower.dsh.install import INSTALLED_FILE, DshInstallation, executable_name
from nekopower.dsh.profile import DshPluginError, DshUnavailable

from .host_fakes import wait_until

TAG = "linux-x64"
OFFICIAL = "@deepseek-ai/dsh-experimental-tool-worktree"
FIRST, SECOND = "https://first.test", "https://second.test"


class Dsh(DshInstallation):
    """An installation whose program is the stand-in."""

    def __init__(self, root: Path, registries: "Registries") -> None:
        super().__init__(root, transport=httpx.MockTransport(registries))
        program = self.runtime_dir()
        program.mkdir(parents=True)
        (program / INSTALLED_FILE).write_text("{}", encoding="utf-8")
        (program / executable_name(TAG)).write_text("", encoding="utf-8")
        directory = pnpm.program_dir(root)
        directory.mkdir(parents=True)
        (directory / pnpm.program_name()).write_text("", encoding="utf-8")

    def program(self) -> tuple[str, ...] | None:
        return (sys.executable, str(Path(__file__).with_name("fake_dsh_plugins.py"))) if self.installed() else None

    def platform(self) -> str:
        return TAG

    # -- what a test looks at

    @property
    def profile(self) -> Path:
        return profile.profile_dir(self.home())

    def manifest(self) -> dict[str, Any]:
        return json.loads((self.profile / "package.json").read_text("utf-8"))

    def write_manifest(self, package: dict[str, Any]) -> None:
        (self.profile / "package.json").write_text(json.dumps(package), "utf-8")

    def bundles(self) -> list[str]:
        return self.manifest()["dsh"]["profile"]["bundles"][2:]

    def calls(self) -> list[dict[str, Any]]:
        path = self.root() / "calls.json"
        return json.loads(path.read_text("utf-8")) if path.exists() else []

    def listed(self, name: str) -> dict[str, Any]:
        return next(plugin for plugin in self.plugins() if plugin["name"] == name)

    def operation(self) -> dict[str, Any]:
        return self.plugin_manager.overview()["plugin_operation"]

    async def change(self, action: str, package: str = "", **kwargs: Any) -> dict[str, Any]:
        await self.plugin_manager.start(action, package, **kwargs)
        await self.plugin_manager.settled()
        return self.operation()


class Registries:
    """The package registries as the host asks whether they answer; those in ``silent`` do not."""

    def __init__(self) -> None:
        self.silent: set[str] = set()
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = f"{request.url.scheme}://{request.url.host}"
        self.asked.append(host)
        if host in self.silent:
            raise httpx.ConnectError("no answer", request=request)
        return httpx.Response(200, json={})


@pytest.fixture
def registries(monkeypatch: pytest.MonkeyPatch) -> Registries:
    from nekopower.dsh import install

    monkeypatch.setattr(install, "platform_tag", lambda: TAG)
    monkeypatch.setattr(nekopower_settings, "DSH_PNPM_REGISTRIES", (FIRST, SECOND))
    return Registries()


@pytest.fixture
async def dsh(tmp_path: Path, registries: Registries) -> Any:
    made = Dsh(tmp_path / "dsh", registries)
    yield made
    await made.plugin_manager.aclose()


def _directory(tmp_path: Path, name: str = "mine", **manifest: Any) -> Path:
    directory = tmp_path / "a folder" / name
    directory.mkdir(parents=True)
    package = {"name": name, "version": "0.0.1", "dsh": {"bundle": {"patch": "./p.yml"}}, **manifest}
    (directory / "package.json").write_text(json.dumps(package), encoding="utf-8")
    return directory


async def _refused(dsh: Dsh, action: str, package: Any = "", **kwargs: Any) -> str:
    with pytest.raises(DshPluginError) as refused:
        await dsh.plugin_manager.start(action, package, **kwargs)
    return refused.value.code


# ---------------------------------------------------------------------------
# Installing
# ---------------------------------------------------------------------------


async def test_a_package_is_installed_switched_on_noted_and_looked_at(dsh: Dsh, registries: Registries) -> None:
    ended: list[bool] = []

    async def end_dsh(now: bool) -> bool:
        ended.append(now)
        return True

    dsh.plugin_manager.bind(end_dsh)
    done = await dsh.change("install", "good", confirmed=True)

    assert (done["state"], done["error_code"], done["applied"]) == ("done", None, True)
    assert dsh.listed("good") == {
        "name": "good", "version": "^1.2.3", "installed_version": "1.2.3", "source": "package", "enabled": True,
        "confirmed": True, "load": "loaded", "load_error": None, "pending_restart": False,
    }
    assert ended == [False]
    assert profile.confirmed_plugins(dsh.plugin_manager.registry()) == {"good": "^1.2.3"}
    (call,) = dsh.calls()
    assert call["arguments"] == ["add", "good"]
    root = dsh.root()
    assert Path(call["path"]) == pnpm.program_dir(root)
    environment = call["environment"]
    assert environment["DSH_HOME"] == str(dsh.home()) and environment["pnpm_config_registry"] == FIRST + "/"
    # pnpm keeps nothing in the user's own directories, and is told nothing on its command line.
    assert [environment[f"pnpm_config_{name}_dir"] for name in ("store", "cache", "state")] == [
        str(root / "pnpm" / name) for name in ("store", "cache", "state")
    ]
    assert "pnpm_config_minimum_release_age" not in environment
    assert registries.asked == [FIRST]
    assert not (dsh.profile / "package.json.lock").exists()


async def test_a_directory_is_installed_by_its_whole_path_without_a_registry(
    dsh: Dsh, tmp_path: Path, registries: Registries
) -> None:
    registries.silent = {FIRST, SECOND}
    directory = _directory(tmp_path)

    done = await dsh.change("install", str(directory), confirmed=True)

    assert done["state"] == "done", done["error"]
    assert dsh.calls()[0]["arguments"] == ["add", str(directory)] and registries.asked == []
    mine = dsh.listed("mine")
    assert (mine["source"], mine["version"], mine["confirmed"]) == ("local", f"link:{directory.as_posix()}", True)


@pytest.mark.parametrize("package", [
    "", "   ", None, 7, "--global evil", "-g", "https://example.test/x.tgz", "user/repo", "github:user/repo",
    "git+ssh://host/x.git", "alias@npm:other", "file:../x", "./here", "../up", "@scope", "@scope/", "two names", "good;rm",
    "good@>=1 <2", "good@https://example.test/x.tgz", "a" * 215,
])
async def test_what_is_neither_a_package_name_nor_a_directory_is_not_passed_on(dsh: Dsh, package: Any) -> None:
    assert await _refused(dsh, "install", package, confirmed=True) == "dsh_plugin_bad_package"
    assert dsh.calls() == [] and dsh.plugin_manager.overview()["plugin_operation"] is None


@pytest.mark.parametrize("package", ["good", "@scope/good", "good@1.2.3", "good@^1.2", "good@~1", "good@latest", "good@*"])
def test_package_names_with_a_version_or_a_tag_are_passed_on_whole(package: str) -> None:
    name, argument = plugins_module._parse_package(f" {package} ")
    assert argument == package and package.startswith(name) and package[len(name):][:1] in ("", "@")


@pytest.mark.parametrize(("manifest", "code"), [
    (None, "dsh_plugin_bad_package"),
    ({"name": "../escape"}, "dsh_plugin_bad_package"),
    ({"name": "good@1.0.0"}, "dsh_plugin_bad_package"),
    ({"dsh": {}}, "dsh_plugin_not_bundle"),
])
async def test_a_directory_without_a_plugin_in_it_is_refused_before_anything_runs(
    dsh: Dsh, tmp_path: Path, manifest: dict[str, Any] | None, code: str
) -> None:
    directory = tmp_path / "empty"
    directory.mkdir()
    if manifest is not None:
        directory = _directory(tmp_path, **{"name": "mine", **manifest})
    assert await _refused(dsh, "install", str(directory), confirmed=True) == code
    assert dsh.calls() == []


async def test_nothing_is_installed_that_the_user_did_not_confirm(dsh: Dsh) -> None:
    assert await _refused(dsh, "install", "good") == "dsh_plugin_unconfirmed"
    assert dsh.calls() == []


async def test_without_dsh_there_is_nothing_to_change(dsh: Dsh) -> None:
    (dsh.runtime_dir() / INSTALLED_FILE).unlink()
    for action in plugins_module.ACTIONS:
        assert await _refused(dsh, action, "good", confirmed=True) == "dsh_not_installed"


@pytest.mark.parametrize(("package", "code"), [
    ("scripted", "dsh_plugin_build_scripts"),
    ("too-new", "dsh_plugin_incompatible"),
    ("absent", "dsh_plugin_not_found"),
    ("library", "dsh_plugin_not_bundle"),
    ("elsewhere", "dsh_plugin_platform"),
])
async def test_a_package_that_cannot_be_used_is_told_by_its_code_and_taken_back(dsh: Dsh, package: str, code: str) -> None:
    await dsh.change("install", "good", confirmed=True)
    before = [(dsh.profile / name).read_bytes() for name in ("package.json", "pnpm-lock.yaml")]

    failed = await dsh.change("install", package, confirmed=True)

    assert (failed["state"], failed["error_code"]) == ("failed", code)
    assert package in failed["error"]
    # As if it had never been asked for: pnpm would otherwise trip over it with every later command.
    assert [(dsh.profile / name).read_bytes() for name in ("package.json", "pnpm-lock.yaml")] == before
    assert profile.confirmed_plugins(dsh.plugin_manager.registry()) == {"good": "^1.2.3"}


@pytest.mark.parametrize("repaired", [True, False], ids=["put-back", "not-to-be-had"])
async def test_after_an_update_that_fails_the_version_there_was_is_back_or_the_plugin_off(
    dsh: Dsh, repaired: bool
) -> None:
    """The list says the old version, and dsh loads what is there: never the one that could not be used."""
    await dsh.change("install", "good", confirmed=True)
    await dsh.change("install", "other", confirmed=True)
    if not repaired:
        (dsh.root() / "no-install").write_text("", encoding="utf-8")

    failed = await dsh.change("install", "good@9", confirmed=True)

    assert failed["error_code"] == "dsh_plugin_build_scripts"
    assert dsh.calls()[-1]["arguments"] == ["install", "--frozen-lockfile"]
    good = dsh.listed("good")
    assert (good["version"], good["installed_version"] == "1.2.3", good["enabled"]) == ("^1.2.3", repaired, repaired)
    assert dsh.listed("other")["enabled"] is True
    assert dsh.plugin_manager.overview()["plugins_confirmed"] is True


async def test_the_next_registry_is_tried_only_for_what_it_may_have(
    dsh: Dsh, registries: Registries, monkeypatch: pytest.MonkeyPatch
) -> None:
    unreliable = "https://unreliable.test"
    monkeypatch.setattr(nekopower_settings, "DSH_PNPM_REGISTRIES", (FIRST, unreliable, SECOND))
    registries.silent = {FIRST}

    assert (await dsh.change("install", "good", confirmed=True))["state"] == "done"
    assert [call["environment"]["pnpm_config_registry"] for call in dsh.calls()] == [unreliable + "/", SECOND + "/"]
    # The one that delivered is the one a removal names, without asking it.
    asked = len(registries.asked)
    assert (await dsh.change("remove", "good"))["state"] == "done"
    removal = dsh.calls()[-1]["environment"]
    assert removal["pnpm_config_registry"] == SECOND + "/" and len(registries.asked) == asked
    # And pnpm asks none either: it would want to know how old the packages that stay are.
    assert removal["pnpm_config_minimum_release_age"] == "0"

    # Refused for what it is, whoever it comes from.
    monkeypatch.setattr(nekopower_settings, "DSH_PNPM_REGISTRIES", (SECOND, "https://third.test"))
    tried = len(dsh.calls())
    assert (await dsh.change("install", "scripted", confirmed=True))["error_code"] == "dsh_plugin_build_scripts"
    assert len(dsh.calls()) == tried + 1
    registries.silent = {SECOND, "https://third.test"}
    assert (await dsh.change("install", "good", confirmed=True))["error_code"] == "dsh_plugin_network"


async def test_installed_again_a_plugin_that_was_off_is_on_and_its_new_source_confirmed(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    await dsh.change("disable", "good")
    assert dsh.bundles() == []

    assert (await dsh.change("install", "good@2", confirmed=True))["state"] == "done"

    assert dsh.bundles() == ["good"] and dsh.listed("good")["confirmed"] is True
    assert profile.confirmed_plugins(dsh.plugin_manager.registry()) == {"good": "2"}


async def test_a_plugin_that_keeps_dsh_from_starting_is_not_kept(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    # A new one is taken back, and so is another version of one there was.
    for package in ("breaks-dsh", "good@8"):
        failed = await dsh.change("install", package, confirmed=True)
        assert (failed["state"], failed["error_code"]) == ("failed", "dsh_plugin_breaks_dsh")
        assert "the composed profile is broken" in failed["error"]
        assert dsh.bundles() == ["good"] and dsh.manifest()["dependencies"] == {"good": "^1.2.3"}
        assert dsh.listed("good")["installed_version"] == "1.2.3" and dsh.listed("good")["confirmed"] is True
    # One that is there already is switched off again.
    await dsh.change("disable", "good")
    module = dsh.profile / "node_modules" / "good" / "package.json"
    module.write_text(json.dumps({**json.loads(module.read_text("utf-8")), "version": "8.0.0"}), encoding="utf-8")
    assert (await dsh.change("enable", "good"))["error_code"] == "dsh_plugin_breaks_dsh"
    assert dsh.bundles() == []


async def test_a_plugin_that_was_on_is_not_switched_off_for_the_fault_of_another(dsh: Dsh) -> None:
    for package in ("good", "other"):
        await dsh.change("install", package, confirmed=True)
    module = dsh.profile / "node_modules" / "other" / "package.json"
    module.write_text(json.dumps({**json.loads(module.read_text("utf-8")), "version": "8.0.0"}), encoding="utf-8")
    failed = await dsh.change("enable", "good")
    assert failed["error_code"] == "dsh_plugin_breaks_dsh" and dsh.bundles() == ["good", "other"]
    # The one at fault can be removed whatever dsh says meanwhile.
    assert (await dsh.change("remove", "other"))["state"] == "done" and dsh.listed("good")["load"] == "loaded"


async def test_after_an_update_from_elsewhere_fails_the_contents_are_put_back_too(
    dsh: Dsh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its ``package.json`` may be the same, and what is behind it another plugin."""
    manager = dsh.plugin_manager
    one, two = _directory(tmp_path / "one"), _directory(tmp_path / "two")
    manager.approve(f"neko-dsh-plugin add 'file:{one}'", "")
    assert (await manager.serve_command(str(tmp_path), ["add", f"file:{one}"]))[0] == 0

    def refuse(*_args: Any) -> None:
        raise DshPluginError("dsh_plugin_failed", "no")

    monkeypatch.setattr(manager, "_accept", refuse)
    manager.approve(f"neko-dsh-plugin add 'file:{two}'", "")
    assert (await manager.serve_command(str(tmp_path), ["add", f"file:{two}"]))[0] == 1
    assert dsh.calls()[-1]["arguments"] == ["install", "--frozen-lockfile"]
    assert dsh.manifest()["dependencies"] == {"mine": f"file:{one.as_posix()}"} and dsh.bundles() == ["mine"]


@pytest.mark.parametrize("repaired", [True, False], ids=["put-back", "not-to-be-had"])
async def test_a_copy_from_elsewhere_that_cannot_be_put_back_is_switched_off(
    dsh: Dsh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    """Its ``package.json`` says it is what it was: only pnpm putting the lockfile's back shows that it is."""
    manager = dsh.plugin_manager
    one, two = _directory(tmp_path / "one"), _directory(tmp_path / "two")
    manager.approve(f"neko-dsh-plugin add 'file:{one}'", "")
    assert (await manager.serve_command(str(tmp_path), ["add", f"file:{one}"]))[0] == 0
    if not repaired:
        (dsh.root() / "no-install").write_text("", encoding="utf-8")

    def refuse(*_args: Any) -> None:
        raise DshPluginError("dsh_plugin_failed", "no")

    monkeypatch.setattr(manager, "_accept", refuse)
    manager.approve(f"neko-dsh-plugin add 'file:{two}'", "")
    assert (await manager.serve_command(str(tmp_path), ["add", f"file:{two}"]))[0] == 1
    assert dsh.bundles() == (["mine"] if repaired else [])


async def test_one_stopped_before_the_list_says_what_was_put_in_its_place_is_put_back_all_the_same(
    dsh: Dsh, tmp_path: Path
) -> None:
    """pnpm replaces what is installed first and writes the list after: stopped in between, only the name tells."""
    manager = dsh.plugin_manager
    await dsh.change("install", "good", confirmed=True)
    saved = await asyncio.to_thread(manager._save)
    calls = len(dsh.calls())
    await manager._undo(dsh.root(), saved)
    assert len(dsh.calls()) == calls
    await manager._undo(dsh.root(), saved, ["good", "absent"])
    assert dsh.calls()[-1]["arguments"] == ["install", "--frozen-lockfile"] and dsh.bundles() == ["good"]


async def test_an_update_within_its_range_is_looked_at_and_taken_back_too(dsh: Dsh) -> None:
    """The list says the same before and after: only what is installed tells that it is another version."""
    await dsh.change("install", "good", confirmed=True)
    dsh.plugin_manager.approve("neko-dsh-plugin update good", str(dsh.root()))
    code, said = await dsh.plugin_manager.serve_command(str(dsh.root()), ["update", "good"])
    assert code == 1 and "does not start" in said
    assert (dsh.listed("good")["installed_version"], dsh.listed("good")["enabled"]) == ("1.2.3", True)
    assert dsh.manifest()["dependencies"] == {"good": "^1.2.3"}


async def test_a_dsh_that_did_not_start_before_does_not_cost_the_next_plugin_its_place(dsh: Dsh) -> None:
    for package in ("good", "other"):
        await dsh.change("install", package, confirmed=True)
    await dsh.change("disable", "good")
    module = dsh.profile / "node_modules" / "other" / "package.json"
    module.write_text(json.dumps({**json.loads(module.read_text("utf-8")), "version": "8.0.0"}), encoding="utf-8")
    # Neither one added nor one switched on is blamed for it, and both stay as asked.
    assert (await dsh.change("install", "@scope/good", confirmed=True))["state"] == "done"
    assert (await dsh.change("enable", "good"))["state"] == "done"
    assert dsh.bundles() == ["other", "@scope/good", "good"]
    assert {plugin["load"] for plugin in dsh.plugins() if plugin["enabled"]} == {"failed"}


async def test_an_install_can_be_taken_back_until_it_stands_and_not_after(
    dsh: Dsh, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, stopped = dsh.plugin_manager, []
    check, tidy = manager._check, manager._tidy

    async def pressed_while_it_is_looked_at() -> Any:
        stopped.append(manager.cancel())
        return await check()

    await manager._ready_profile()
    with monkeypatch.context() as patch:
        patch.setattr(manager, "_check", pressed_while_it_is_looked_at)
        assert (await dsh.change("install", "good", confirmed=True))["state"] == "cancelled"
    assert stopped == [True] and dsh.plugins() == [] and profile.confirmed_plugins(manager.registry()) == {}

    def pressed_after_that() -> None:
        stopped.append(manager.cancel())
        tidy()

    monkeypatch.setattr(manager, "_tidy", pressed_after_that)
    assert (await dsh.change("install", "good", confirmed=True))["state"] == "done"
    assert stopped == [True, False] and dsh.bundles() == ["good"]


async def test_a_dsh_that_does_not_answer_in_time_is_not_taken_for_one_that_would_not_start(
    dsh: Dsh, monkeypatch: pytest.MonkeyPatch
) -> None:
    await dsh.change("install", "good", confirmed=True)
    monkeypatch.setattr(nekopower_settings, "DSH_PLUGIN_CHECK_SECONDS", 0.0)
    done = await dsh.change("install", "@scope/good", confirmed=True)
    assert done["state"] == "done" and dsh.bundles() == ["good", "@scope/good"]
    assert dsh.listed("good")["load"] == "unchecked"


# ---------------------------------------------------------------------------
# Switching and removing
# ---------------------------------------------------------------------------


async def test_a_plugin_inside_dsh_is_switched_on_once_confirmed_and_needs_no_pnpm(dsh: Dsh) -> None:
    (pnpm.program_dir(dsh.root()) / pnpm.program_name()).unlink()
    # dsh never ran: its profile is made on the way.
    assert await _refused(dsh, "enable", OFFICIAL) == "dsh_plugin_unconfirmed"
    assert dsh.bundles() == []

    assert (await dsh.change("enable", OFFICIAL, confirmed=True))["state"] == "done"

    worktree = dsh.listed(OFFICIAL)
    assert (worktree["source"], worktree["load"], worktree["confirmed"]) == ("official", "loaded", True)
    overview = dsh.plugin_manager.overview()
    assert {"name": OFFICIAL, "enabled": True} in overview["official_plugins"] and overview["plugins_confirmed"] is True
    assert dsh.calls() == []
    # It is switched off and on again without asking once more, and cannot be removed.
    assert (await dsh.change("disable", OFFICIAL))["state"] == "done"
    assert dsh.plugins() == [] and profile.uses_stock_tool_presentation(dsh.home())
    assert (await dsh.change("enable", OFFICIAL))["state"] == "done"
    assert await _refused(dsh, "remove", OFFICIAL) == "dsh_plugin_official"


async def test_a_plugin_added_past_the_host_counts_only_once_it_is_confirmed(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    package = dsh.manifest()
    package["dependencies"]["other"] = "^2.0.0"
    package["dsh"]["profile"]["bundles"].append("other")
    dsh.write_manifest(package)
    module = dsh.profile / "node_modules" / "other"
    module.mkdir(parents=True)
    (module / "package.json").write_text('{"dsh": {"bundle": {"patch": "x"}}}', encoding="utf-8")

    assert dsh.plugin_manager.overview()["plugins_confirmed"] is False
    assert dsh.listed("other")["confirmed"] is False
    assert await _refused(dsh, "enable", "other") == "dsh_plugin_unconfirmed"
    assert (await dsh.change("enable", "other", confirmed=True))["state"] == "done"
    assert dsh.plugin_manager.overview()["plugins_confirmed"] is True
    # dsh takes it, and nothing of it has a part in this profile.
    assert dsh.listed("other")["load"] == "empty"


async def test_a_confirmed_name_with_another_package_behind_it_is_confirmed_anew(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    await dsh.change("disable", "good")
    package = dsh.manifest()
    package["dependencies"]["good"] = "link:D:/elsewhere"
    dsh.write_manifest(package)
    assert dsh.listed("good")["confirmed"] is False
    assert await _refused(dsh, "enable", "good") == "dsh_plugin_unconfirmed"
    assert (await dsh.change("enable", "good", confirmed=True))["state"] == "done"
    assert profile.confirmed_plugins(dsh.plugin_manager.registry()) == {"good": "link:D:/elsewhere"}


async def test_what_dsh_does_not_have_is_not_switched_or_removed(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    for action in ("enable", "disable", "remove"):
        for name in ("absent", "", profile.OWN_BUNDLES[0]):
            assert await _refused(dsh, action, name, confirmed=True) == "dsh_plugin_unknown"
    # On the list by hand and nowhere else: it can be taken off it, and dsh says why it skips it.
    package = dsh.manifest()
    package["dsh"]["profile"]["bundles"].append("ghost")
    dsh.write_manifest(package)
    assert await _refused(dsh, "enable", "ghost", confirmed=True) == "dsh_plugin_unknown"
    assert await _refused(dsh, "remove", "ghost") == "dsh_plugin_unknown"
    await dsh.plugin_manager._check()
    assert (dsh.listed("ghost")["source"], dsh.listed("ghost")["load"]) == ("unknown", "skipped")
    assert "cannot resolve" in dsh.listed("ghost")["load_error"]
    assert (await dsh.change("disable", "ghost"))["state"] == "done" and dsh.bundles() == ["good"]


async def test_removed_a_plugin_is_gone_with_what_was_confirmed_of_it_and_what_pnpm_left(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    await dsh.change("install", "other", confirmed=True)

    assert (await dsh.change("remove", "other"))["state"] == "done"
    assert dsh.bundles() == ["good"]
    assert profile.confirmed_plugins(dsh.plugin_manager.registry()) == {"good": "^1.2.3"}
    assert (dsh.profile / "node_modules" / "good").is_dir()

    assert (await dsh.change("remove", "good"))["state"] == "done"
    assert profile.uses_stock_tool_presentation(dsh.home())
    assert sorted(item.name for item in dsh.profile.iterdir()) == [
        ".plugin-manager", "cordis.patch.yml", "cordis.yml", "package.json",
    ]


async def test_links_to_removed_packages_go_and_what_they_lead_to_stays(dsh: Dsh, tmp_path: Path) -> None:
    await dsh.change("install", "good", confirmed=True)
    await dsh.change("install", "other", confirmed=True)
    target = _directory(tmp_path, "linked")
    modules = dsh.profile / "node_modules"
    (modules / "@scope").mkdir()
    for link in (modules / "linked", modules / "@scope" / "linked", modules / "good-link"):
        _link(link, target)
    package = dsh.manifest()
    package["dependencies"]["good-link"] = "link:there"
    dsh.write_manifest(package)

    await dsh.change("remove", "other")

    assert not (modules / "linked").exists() and not (modules / "@scope" / "linked").exists()
    # One that is still wanted, a package that is no link and the directory behind the links are left alone.
    assert (modules / "good-link" / "package.json").is_file() and (modules / "good").is_dir()
    assert (target / "package.json").is_file()


async def test_with_the_last_plugin_all_pnpm_installed_goes_and_a_directory_it_linked_to_stays(
    dsh: Dsh, tmp_path: Path
) -> None:
    await dsh.change("install", "good", confirmed=True)
    target = _directory(tmp_path, "linked")
    _link(dsh.profile / "node_modules" / "linked", target)
    assert (await dsh.change("remove", "good"))["state"] == "done"
    assert not (dsh.profile / "node_modules").exists()
    # The user's own files, behind the link.
    assert (target / "package.json").is_file()


def _link(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


async def test_only_the_last_logs_are_kept(dsh: Dsh, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nekopower_settings, "DSH_PLUGIN_LOGS_KEPT", 2)
    for _ in range(2):
        await dsh.change("install", "good", confirmed=True)
        await dsh.change("remove", "good")
        # Their times tell them apart.
        await asyncio.sleep(0.02)
    logs = dsh.profile / ".plugin-manager" / "logs"
    assert sorted(item.name for item in logs.iterdir()) == ["operation-000003", "operation-000004"]


# ---------------------------------------------------------------------------
# One at a time, and stopping it
# ---------------------------------------------------------------------------


async def _under_way(dsh: Dsh, package: str = "slow") -> None:
    await dsh.plugin_manager.start("install", package, confirmed=True)
    waiting = dsh.profile.parent / "waiting"
    await wait_until(waiting.exists, what="dsh at work")


async def test_an_install_that_is_cancelled_is_ended_and_undone(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    before = (dsh.profile / "package.json").read_bytes()
    await _under_way(dsh)
    holder = int((dsh.profile / "package.json.lock").read_text("ascii"))
    assert "slow" in dsh.manifest()["dependencies"] and dsh.operation()["phase"] == "packages"

    assert dsh.plugin_manager.cancel() is True
    # A second press does not cut short how it cleans up.
    assert dsh.plugin_manager.cancel() is False
    await dsh.plugin_manager.settled()

    assert (dsh.operation()["state"], dsh.operation()["error_code"]) == ("cancelled", "dsh_plugin_cancelled")
    assert (dsh.profile / "package.json").read_bytes() == before
    assert not _alive(holder) and not (dsh.profile / "package.json.lock").exists()
    assert profile.confirmed_plugins(dsh.plugin_manager.registry()) == {"good": "^1.2.3"}
    # Nothing is under way any more.
    assert dsh.plugin_manager.cancel() is False
    assert (await dsh.change("install", "other", confirmed=True))["state"] == "done"


async def test_undoing_a_failed_install_is_not_cut_short(dsh: Dsh, monkeypatch: pytest.MonkeyPatch) -> None:
    manager, stopped = dsh.plugin_manager, []
    undo = manager._undo_packages

    def pressed_meanwhile(saved: Any) -> None:
        stopped.append(manager.cancel())
        undo(saved)

    monkeypatch.setattr(manager, "_undo_packages", pressed_meanwhile)
    failed = await dsh.change("install", "scripted", confirmed=True)
    assert stopped == [False] and failed["error_code"] == "dsh_plugin_build_scripts"
    assert dsh.manifest()["dependencies"] == {}


def _alive(pid: int) -> bool:
    import psutil

    return psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE


async def test_an_install_that_takes_too_long_is_ended_and_undone(dsh: Dsh, monkeypatch: pytest.MonkeyPatch) -> None:
    await dsh.change("install", "good", confirmed=True)
    monkeypatch.setattr(nekopower_settings, "DSH_PLUGIN_SECONDS", 2.0)
    failed = await dsh.change("install", "slow", confirmed=True)
    assert (failed["state"], failed["error_code"]) == ("failed", "dsh_plugin_timeout")
    assert list(dsh.manifest()["dependencies"]) == ["good"]


async def test_what_was_confirmed_is_taken_back_with_an_install_that_is_undone(
    dsh: Dsh, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise the version that is back would count as one nobody confirmed."""
    await dsh.change("install", "good", confirmed=True)
    manager = dsh.plugin_manager
    accept = manager._accept

    def cancelled_meanwhile(*args: Any) -> None:
        accept(*args)
        raise DshPluginError("dsh_plugin_locked", "too late")

    monkeypatch.setattr(manager, "_accept", cancelled_meanwhile)
    for package in ("good@2", "other"):
        assert (await dsh.change("install", package, confirmed=True))["error_code"] == "dsh_plugin_locked"
        assert dsh.manifest()["dependencies"] == {"good": "^1.2.3"}
        assert profile.confirmed_plugins(manager.registry()) == {"good": "^1.2.3"}
    assert manager.overview()["plugins_confirmed"] is True


async def test_one_change_at_a_time_and_none_while_dsh_is_changed_itself(dsh: Dsh) -> None:
    await _under_way(dsh)
    for action in plugins_module.ACTIONS:
        assert await _refused(dsh, action, OFFICIAL if action != "install" else "good", confirmed=True) == "dsh_plugin_busy"
    code, said = await dsh.plugin_manager.serve_command(str(dsh.root()), ["remove", "slow"])
    assert code == 1 and "under way" in said
    # Nor is dsh taken away under it.
    with pytest.raises(DshUnavailable, match="in use"):
        await dsh.uninstall()
    assert dsh.installed()
    dsh.plugin_manager.cancel()
    await dsh.plugin_manager.settled()

    async with dsh._lock:
        assert dsh.changing
        assert await _refused(dsh, "install", "good", confirmed=True) == "dsh_plugin_busy"


async def test_closing_the_host_ends_what_is_under_way(dsh: Dsh) -> None:
    await _under_way(dsh)
    holder = int((dsh.profile / "package.json.lock").read_text("ascii"))
    await dsh.plugin_manager.aclose()
    assert not _alive(holder) and not dsh.plugin_manager.busy
    assert dsh.manifest()["dependencies"] == {} and dsh.operation()["state"] == "cancelled"


# ---------------------------------------------------------------------------
# The lock dsh takes
# ---------------------------------------------------------------------------


async def test_the_lock_of_a_dsh_at_work_is_waited_for_and_one_left_behind_taken_over(
    dsh: Dsh, monkeypatch: pytest.MonkeyPatch
) -> None:
    await dsh.change("install", "good", confirmed=True)
    monkeypatch.setattr(nekopower_settings, "DSH_PLUGIN_LOCK_SECONDS", 0.2)
    lock = dsh.profile / "package.json.lock"

    lock.write_bytes(f"{os.getpid()}\n".encode())
    assert (await dsh.change("disable", "good"))["error_code"] == "dsh_plugin_locked"
    # Half written: that says nothing of who holds it.
    lock.write_bytes(b"12")
    assert (await dsh.change("disable", "good"))["error_code"] == "dsh_plugin_locked"
    assert lock.read_bytes() == b"12" and dsh.bundles() == ["good"]

    lock.write_bytes(f"{_gone()}\n".encode())
    assert (await dsh.change("disable", "good"))["state"] == "done"
    assert dsh.bundles() == [] and [item.name for item in dsh.profile.glob("package.json.*")] == []


def _gone() -> int:
    """The id of a process that is over."""
    process = subprocess.Popen([sys.executable, "-c", ""])
    process.wait()
    return process.pid


async def test_what_else_is_in_the_manifest_is_kept(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    dsh.write_manifest({**dsh.manifest(), "description": "说明"})
    await dsh.change("disable", "good")
    assert dsh.manifest()["description"] == "说明"
    assert (dsh.profile / "package.json").read_text("utf-8").endswith("}\n")


async def test_a_dsh_that_gave_no_answer_is_asked_again_after_a_while(dsh: Dsh, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = dsh.plugin_manager
    await manager._ready_profile()
    with monkeypatch.context() as patch:
        patch.setattr(nekopower_settings, "DSH_PLUGIN_CHECK_SECONDS", 0.0)
        await dsh.change("enable", OFFICIAL, confirmed=True)
    # Not with every look at the page.
    await manager.look()
    assert manager._looking is None and dsh.listed(OFFICIAL)["load"] == "unchecked"
    monkeypatch.setattr(nekopower_settings, "DSH_PLUGIN_LOOK_AGAIN_SECONDS", 0.0)
    await manager.look()
    await manager._looking
    assert dsh.listed(OFFICIAL)["load"] == "loaded"


# ---------------------------------------------------------------------------
# What is shown
# ---------------------------------------------------------------------------


async def test_a_dsh_started_with_other_plugins_is_to_be_started_again(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    old = dsh.plugin_manager.state()
    assert dsh.plugin_manager.overview([old])["plugins_pending_restart"] is False

    await dsh.change("install", "other", confirmed=True)
    overview = dsh.plugin_manager.overview([old])
    assert overview["plugins_pending_restart"] is True
    assert {plugin["name"]: plugin["pending_restart"] for plugin in overview["plugins"]} == {"good": False, "other": True}
    await dsh.change("disable", "good")
    overview = dsh.plugin_manager.overview([old, dsh.plugin_manager.state()])
    assert {plugin["name"]: plugin["pending_restart"] for plugin in overview["plugins"]} == {"good": True, "other": True}


async def test_what_dsh_loads_is_looked_up_once_when_it_is_not_known(dsh: Dsh, monkeypatch: pytest.MonkeyPatch) -> None:
    await dsh.change("install", "good", confirmed=True)
    # As in a host that was just started.
    fresh = DshUsing(dsh)
    looked: list[int] = []
    check = fresh._check

    async def counted() -> Any:
        looked.append(1)
        return await check()

    monkeypatch.setattr(fresh, "_check", counted)
    assert fresh.listing()[0]["load"] == "unchecked"
    for _ in range(3):
        await fresh.look()
    assert fresh._looking is not None
    await fresh._looking
    await fresh.look()
    assert fresh.listing()[0]["load"] == "loaded" and looked == [1]
    # And not at all with no plugin on.
    await dsh.change("disable", "good")
    await fresh.look()
    assert looked == [1]


def DshUsing(dsh: Dsh) -> plugins_module.DshPlugins:  # noqa: N802 - reads as the class it makes
    return plugins_module.DshPlugins(dsh)


async def test_a_restart_ends_dsh_whoever_is_in_it(dsh: Dsh) -> None:
    ended: list[bool] = []

    async def end_dsh(now: bool) -> bool:
        ended.append(now)
        return now

    dsh.plugin_manager.bind(end_dsh)
    assert (await dsh.change("enable", OFFICIAL, confirmed=True))["applied"] is False
    assert (await dsh.change("restart"))["applied"] is True
    assert ended == [False, True]


async def test_a_dsh_that_cannot_be_ended_does_not_undo_the_change(dsh: Dsh) -> None:
    async def end_dsh(_now: bool) -> bool:
        raise RuntimeError("no")

    dsh.plugin_manager.bind(end_dsh)
    done = await dsh.change("enable", OFFICIAL, confirmed=True)
    assert (done["state"], done["applied"]) == ("done", False) and dsh.bundles() == [OFFICIAL]
    assert (await dsh.change("restart"))["state"] == "failed"


async def test_a_list_that_cannot_be_read_is_told_as_that(dsh: Dsh) -> None:
    await dsh.change("enable", OFFICIAL, confirmed=True)
    for text in ("{not json", '{"dsh": {"profile": {"bundles": [1]}}}', "[]"):
        (dsh.profile / "package.json").write_text(text, "utf-8")
        assert await _refused(dsh, "disable", OFFICIAL) == "dsh_plugin_profile"
        overview = dsh.plugin_manager.overview()
        assert overview["plugins"] == [] and overview["plugins_confirmed"] is False


# ---------------------------------------------------------------------------
# dsh itself coming and going
# ---------------------------------------------------------------------------


async def test_an_uninstall_ends_a_dsh_that_is_only_asked_what_it_loads(
    dsh: Dsh, monkeypatch: pytest.MonkeyPatch
) -> None:
    await dsh.change("enable", OFFICIAL, confirmed=True)
    manager, ended = dsh.plugin_manager, []
    manager._loads = None

    async def asked() -> Any:
        try:
            await asyncio.sleep(60)
        finally:
            ended.append(dsh.installed())

    monkeypatch.setattr(manager, "_check", asked)
    await manager.look()
    await asyncio.sleep(0)
    await dsh.uninstall()
    # Before its program was taken away under it; nor is one started meanwhile.
    assert ended == [True] and not dsh.installed()
    async with dsh._lock:
        manager._looking = None
        await manager.look()
        assert manager._looking is None


async def test_an_uninstall_waits_for_dsh_asked_on_the_way_and_none_is_asked_while_it_runs(
    dsh: Dsh, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, seen = dsh.plugin_manager, []
    ask, asked, answer = manager._dsh, asyncio.Event(), asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> Any:
        seen.append(("asked", dsh.installed()))
        asked.set()
        await answer.wait()
        return await ask(*args, **kwargs)

    monkeypatch.setattr(manager, "_dsh", held)
    # As ``start`` asks it to make its profile, which is no operation of its own.
    on_the_way = asyncio.ensure_future(manager._ready_profile())
    await asyncio.wait_for(asked.wait(), 10)
    removed = asyncio.ensure_future(dsh.uninstall())
    while not dsh.changing:
        await asyncio.sleep(0.01)
    # It is under way, and does not get on while dsh is asked.
    done, _ = await asyncio.wait({removed}, timeout=0.5)
    assert not done and dsh.installed()
    answer.set()
    await asyncio.wait({on_the_way, removed})
    assert on_the_way.exception() is None and removed.exception() is None and not dsh.installed()
    assert seen == [("asked", True)]
    async with dsh._lock:
        with pytest.raises(DshUnavailable):
            await manager._check()
    assert len(seen) == 1


async def test_an_uninstall_keeps_the_plugins_with_what_was_confirmed_and_a_purge_neither(dsh: Dsh) -> None:
    await dsh.change("install", "good", confirmed=True)
    await dsh.uninstall()
    assert not dsh.installed()
    assert dsh.bundles() == ["good"] and dsh.plugin_manager.overview()["plugins_confirmed"] is True
    await dsh.uninstall(purge=True)
    assert not dsh.home().exists() and not dsh.plugin_manager.registry().exists()


async def test_a_purge_that_cannot_remove_a_plugin_leaves_it_as_one_nobody_confirmed(
    dsh: Dsh, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nekopower.dsh import install

    await dsh.change("install", "good", confirmed=True)
    remove = install._remove

    def held(path: Path, **kwargs: Any) -> None:
        if path.name == "home":
            raise PermissionError("in use")
        remove(path, **kwargs)

    monkeypatch.setattr(install, "_remove", held)
    with pytest.raises(DshUnavailable):
        await dsh.uninstall(purge=True)
    assert dsh.bundles() == ["good"] and dsh.plugin_manager.overview()["plugins_confirmed"] is False


# ---------------------------------------------------------------------------
# The command of a task agent
# ---------------------------------------------------------------------------


async def test_the_command_adds_what_the_user_allowed_and_only_once(dsh: Dsh, tmp_path: Path) -> None:
    manager = dsh.plugin_manager
    here = str(tmp_path)
    code, said = await manager.serve_command(here, ["add", "good"])
    assert code == 1 and "has not allowed" in said and dsh.calls() == []

    manager.approve("cd x && neko-dsh-plugin add good && neko-dsh-plugin add 'other'", str(dsh.root()))
    code, said = await manager.serve_command(here, ["add", "good"])
    assert code == 0 and "+ good" in said and "not in this session" in said
    assert dsh.listed("good")["confirmed"] is True
    # Allowed once: the same again is asked about again. The other call of the line still stands.
    assert (await manager.serve_command(here, ["add", "good"]))[0] == 1
    assert (await manager.serve_command(here, ["add", "evil"]))[0] == 1
    assert (await manager.serve_command(here, ["add", "other"]))[0] == 0
    assert dsh.plugin_manager.overview()["plugins_confirmed"] is True

    # Taking one away, or looking, needs no word of the user's.
    assert (await manager.serve_command(here, ["list"])) == (0, "good 1.2.3 (on)\nother 2.0.0 (on)")
    code, said = await manager.serve_command(here, ["remove", "good"])
    assert code == 0 and [plugin["name"] for plugin in dsh.plugins()] == ["other"]
    assert (await manager.serve_command(here, []))[0] == 1


async def test_a_command_confirms_what_it_names_also_when_that_was_there(dsh: Dsh) -> None:
    """Added by hand before: the user is asked about the command that adds it, and nothing else is confirmed with it."""
    await dsh.change("install", "good", confirmed=True)
    await dsh.change("install", "other", confirmed=True)
    dsh.plugin_manager.registry().unlink()

    dsh.plugin_manager.approve("neko-dsh-plugin add good", str(dsh.root()))
    assert (await dsh.plugin_manager.serve_command(str(dsh.root()), ["add", "good"]))[0] == 0
    assert profile.confirmed_plugins(dsh.plugin_manager.registry()) == {"good": "^1.2.3"}
    # Any other command that names one says nothing of adding it.
    dsh.plugin_manager.approve("neko-dsh-plugin allow-version other@2.0.0", str(dsh.root()))
    await dsh.plugin_manager.serve_command(str(dsh.root()), ["allow-version", "other@2.0.0"])
    assert "other" not in profile.confirmed_plugins(dsh.plugin_manager.registry())


async def test_what_was_allowed_does_not_stand_for_ever(dsh: Dsh, monkeypatch: pytest.MonkeyPatch) -> None:
    dsh.plugin_manager.approve("neko-dsh-plugin add good", str(dsh.root()))
    monkeypatch.setattr(nekopower_settings, "DSH_PLUGIN_APPROVAL_SECONDS", -1.0)
    assert (await dsh.plugin_manager.serve_command(str(dsh.root()), ["add", "good"]))[0] == 1
    assert dsh.calls() == []


@pytest.mark.parametrize(("argument", "whole"), [
    ("./x", "{here}/x"), ("..", "{up}"), ("link:../x", "link:{up}/x"), ("file:x", "file:{here}/x"), ("link:x/y", "link:{here}/x/y"),
    ("x", "x"), ("@a/x", "@a/x"), (".x", ".x"), ("file:/x", "file:/x"), ("file:D:/x", "file:D:/x"), ("link:C:\\x", "link:C:\\x"),
    ("file:///x", "file:///x"), ("npm:x", "npm:x"),
])
def test_which_paths_are_relative(tmp_path: Path, argument: str, whole: str) -> None:
    here = tmp_path / "here"
    expected = whole.format(here=here, up=tmp_path)
    assert os.path.normpath(plugins_module._anchored(argument, str(here))) == os.path.normpath(expected)
    # The same rule says when where the command runs is part of what the user allowed.
    assert bool(plugins_module._RELATIVE.fullmatch(argument)) is ("{" in whole)


async def test_a_path_is_meant_from_where_the_command_ran(dsh: Dsh, tmp_path: Path) -> None:
    directory = _directory(tmp_path)
    # Another directory of that name, where another commission works.
    elsewhere = tmp_path / "elsewhere"
    _directory(elsewhere)
    dsh.plugin_manager.approve("neko-dsh-plugin add ./mine", str(directory.parent))
    for other in (elsewhere / "a folder", tmp_path, Path("")):
        code, said = await dsh.plugin_manager.serve_command(str(other), ["add", "./mine"])
        assert code == 1 and "by its full path" in said and dsh.calls() == []
    code, said = await dsh.plugin_manager.serve_command(str(directory.parent), ["add", "./mine"])
    assert code == 0, said
    assert dsh.calls()[0]["arguments"] == ["add", str(directory)] and dsh.listed("mine")["confirmed"] is True


async def test_a_directory_that_is_copied_is_added_without_a_registry_when_there_is_none(
    dsh: Dsh, tmp_path: Path, registries: Registries
) -> None:
    """``file:`` installs what the directory depends on as well, which may be nothing."""
    directory, manager = _directory(tmp_path), dsh.plugin_manager
    for silent, named in (({FIRST, SECOND}, None), ({FIRST}, SECOND + "/")):
        registries.silent = silent
        manager.approve("neko-dsh-plugin add file:./mine", str(directory.parent))
        code, said = await manager.serve_command(str(directory.parent), ["add", "file:./mine"])
        assert code == 0, said
        assert dsh.calls()[-1]["arguments"] == ["add", f"file:{directory}"]
        assert dsh.calls()[-1]["environment"].get("pnpm_config_registry") == named
        assert dsh.listed("mine")["source"] == "local" and dsh.listed("mine")["confirmed"] is True
    # None answering, as for a command that fetches nothing: the one that last delivered, asked about nothing.
    pnpm.remember_registry(dsh.root(), SECOND)
    registries.silent = {FIRST, SECOND}
    manager.approve("neko-dsh-plugin add file:./mine", str(directory.parent))
    assert (await manager.serve_command(str(directory.parent), ["add", "file:./mine"]))[0] == 0
    environment = dsh.calls()[-1]["environment"]
    assert (environment["pnpm_config_registry"], environment["pnpm_config_minimum_release_age"]) == (SECOND + "/", "0")


@pytest.mark.parametrize("argument", [
    "C:mine", "file:C:mine", "link:d:x", "C:", "~/mine", "file:~/mine", "mine@file:../x", "mine@link:./x", "mine@file:x",
    "mine@./x", "@a/mine@file:../x", "mine@file:C:x",
])
async def test_a_path_on_a_drive_but_from_nowhere_in_particular_is_not_taken(dsh: Dsh, argument: str) -> None:
    dsh.plugin_manager.approve(f"neko-dsh-plugin add {argument}", str(dsh.root()))
    code, said = await dsh.plugin_manager.serve_command(str(dsh.root()), ["add", argument])
    assert code == 1 and "full path" in said and dsh.calls() == []


@pytest.mark.parametrize("windows", [True, False])
@pytest.mark.parametrize("argument", [
    "good", "good@1.2", "@scope/good@^1", "good@latest", "--save-exact", "mine@file:C:/x", "file:\\\\server\\share\\x",
    "//server/share/x", "github:someone/thing", "mine@file://server/share/x", "\\\\?\\C:\\x", "link:\\\\server\\share",
])
def test_what_says_where_it_is_or_is_no_path_is_taken(argument: str, windows: bool) -> None:
    assert not plugins_module._unplaced(argument, windows=windows)


@pytest.mark.parametrize("argument", [
    "/mine", "\\mine", "file:/mine", "link:\\mine", "mine@file:/x", "@a/mine@/x",
    # Two slashes, but no share behind a server: no more a place than one.
    "//server", "///mine", "\\\\server", "\\\\server\\", "file://server", "mine@link:\\\\server\\", "//server//share",
])
def test_a_path_from_the_root_of_no_drive_in_particular_is_taken_only_where_there_are_no_drives(argument: str) -> None:
    assert plugins_module._unplaced(argument, windows=True)
    assert not plugins_module._unplaced(argument, windows=False)


@pytest.mark.parametrize(("arguments", "names"), [
    (["add", "mine@file:/tmp/two"], ["mine"]), (["add", "@a/mine@link:/x", "good@1.2"], ["@a/mine", "good"]),
    (["i", "mine@npm:other@1"], ["mine"]), (["add", "@scope/good@^1", "good@latest"], ["@scope/good", "good"]),
    (["add", "github:someone/thing"], []), (["remove", "mine@file:/x"], []),
])
def test_a_package_given_a_name_of_its_own_is_known_by_it(arguments: list[str], names: list[str]) -> None:
    """What is undone after a failure goes by these: a plugin installed anew under its name may say the same of itself."""
    assert plugins_module._asked_to_add(arguments) == names


async def test_the_command_says_why_it_did_not_work(dsh: Dsh) -> None:
    dsh.plugin_manager.approve("neko-dsh-plugin add scripted", str(dsh.root()))
    code, said = await dsh.plugin_manager.serve_command(str(dsh.root()), ["add", "scripted"])
    assert code == 1 and "ERR_PNPM_IGNORED_BUILDS" in said and dsh.plugins() == []
    (dsh.runtime_dir() / INSTALLED_FILE).unlink()
    code, said = await dsh.plugin_manager.serve_command(str(dsh.root()), ["remove", "x"])
    assert code == 1 and "not installed" in said


async def test_a_command_that_is_given_up_takes_its_work_back(dsh: Dsh) -> None:
    dsh.plugin_manager.approve("neko-dsh-plugin add slow", str(dsh.root()))
    call = asyncio.ensure_future(dsh.plugin_manager.serve_command(str(dsh.root()), ["add", "slow"]))
    await wait_until((dsh.profile.parent / "waiting").exists, what="dsh at work")
    call.cancel()
    await asyncio.wait({call})
    await dsh.plugin_manager.settled()
    assert dsh.manifest()["dependencies"] == {} and dsh.operation()["state"] == "cancelled"
