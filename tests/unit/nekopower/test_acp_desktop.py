"""An adapter that drives the program a desktop app has (``nekopower/acp/desktop.py``, ``install.py``). No desktop app is looked at: they are made up here."""

from __future__ import annotations

import dataclasses
import os
import sys
import types
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest

from nekopower.acp import desktop as desktop_module
from nekopower.acp import releases as table
from nekopower.acp.catalog import KINDS, Desktop, Kind, new_enough
from nekopower.acp.desktop import DesktopPrograms, store_package
from nekopower.acp.errors import AcpUnavailable
from nekopower.acp.install import AgentPrograms
from nekopower.acp.provider import AcpKindDriver
from tests.fake_clock import patch_module_clock
from tests.unit.nekopower.test_acp_catalog import _program
from tests.unit.nekopower.test_acp_install import ADAPTED, NODE, TAG, Maker, _directories, _Host, _idle, _Runtime, _until


class App:
    """The desktop app of a maker: the versions of its program it has, and what each says when it is asked."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.says: dict[str, str] = {}
        self.asked: list[str] = []
        self.programs = DesktopPrograms(packages=lambda name, publisher: [], ask=self.ask)

    @property
    def kind(self) -> Kind:
        return dataclasses.replace(ADAPTED, desktop=Desktop(min_version="1.4.0", places=((str(self.root), "app/*/*/program"),)))

    def brings(self, version: str, says: str | None = None) -> str:
        path = self.root / "app" / version / "abc" / "program"
        path.parent.mkdir(parents=True)
        path.write_bytes(version.encode())
        self.says[str(path)] = f"{version} (Program)" if says is None else says
        return str(path)

    def drops(self, path: str) -> None:
        Path(path).unlink()

    def ask(self, command: tuple[str, ...], args: tuple[str, ...], environment: dict[str, str]) -> str:
        assert args == ("--version",) and environment
        self.asked.append(command[0])
        return self.says[command[0]]


@pytest.fixture
def app(tmp_path: Path) -> App:
    return App(tmp_path / "apps")


@pytest.fixture
def maker() -> Maker:
    return Maker()


# -- finding it ----------------------------------------------------------------


def test_the_newest_is_used_and_each_is_asked_once_what_it_is(app: App) -> None:
    assert app.programs.look(app.kind) is None and app.programs.look(ADAPTED) is None
    ninth = app.brings("1.9.0")
    tenth = app.brings("1.10.0")
    for _ in range(3):
        copy = app.programs.look(app.kind)
        assert (copy.path, copy.version, copy.fits) == (tenth, "1.10.0", True)
    assert app.asked == [tenth]
    # The app comes with another, and takes away what it had: each look finds what there is.
    later = app.brings("1.11.0")
    assert app.programs.look(app.kind).path == later
    app.drops(later)
    app.drops(tenth)
    assert app.programs.look(app.kind).path == ninth and app.asked == [tenth, later, ninth]
    app.drops(ninth)
    assert app.programs.look(app.kind) is None


def test_another_file_in_the_place_of_one_is_asked_anew(app: App) -> None:
    path = app.brings("1.5.0")
    assert app.programs.look(app.kind).version == "1.5.0"
    Path(path).write_bytes(b"another, and longer")
    app.says[path] = "1.6.0"
    assert app.programs.look(app.kind).version == "1.6.0"


def test_one_that_says_nothing_is_passed_over_and_not_asked_again_at_once(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    patch_module_clock(monkeypatch, desktop_module, monotonic=lambda: now[0])
    silent = app.brings("2.0.0", says="")
    assert app.programs.look(app.kind) is None
    older = app.brings("1.5.0")
    assert app.programs.look(app.kind).path == older and app.asked == [silent, older]
    # It was being looked at by a virus scanner, say.
    app.says[silent] = "2.0.0"
    now[0] += desktop_module._SILENT_KEPT_SECONDS + 1
    assert app.programs.look(app.kind).path == silent and app.asked == [silent, older, silent]


def test_one_that_hangs_does_not_hold_up_every_look(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    patch_module_clock(monkeypatch, desktop_module, monotonic=lambda: now[0])
    path = app.brings("2.0.0", says="")

    def hangs(command: tuple[str, ...], args: tuple[str, ...], environment: dict[str, str]) -> str:
        now[0] += 15
        return app.ask(command, args, environment)

    programs = DesktopPrograms(packages=lambda *_app: [], ask=hangs)
    assert programs.look(app.kind) is None and app.asked == [path]
    now[0] += 55
    assert programs.look(app.kind) is None and app.asked == [path]
    now[0] += 10
    assert programs.look(app.kind) is None and app.asked == [path] * 2


def test_where_all_are_too_old_the_newest_of_them_is_told_of(app: App) -> None:
    app.brings("1.2.0")
    newest = app.brings("1.3.9")
    copy = app.programs.look(app.kind)
    assert (copy.path, copy.version, copy.fits) == (newest, "1.3.9", False)


def test_an_app_of_the_store_is_looked_in_first_and_one_without_the_program_passed_over(tmp_path: Path) -> None:
    app = App(tmp_path / "apps")
    loose = app.brings("1.9.0")
    store = {version: tmp_path / "store" / version for version in ("26.2.0", "26.10.0", "26.11.0")}
    for version, root in store.items():
        root.mkdir(parents=True)
        if version != "26.11.0":
            (root / "program").write_bytes(version.encode())
            app.says[str(root / "program")] = "program 1.8.0-alpha.2"
    asked: list[tuple[str, str]] = []

    def packages(name: str, publisher: str) -> list[tuple[str, str]]:
        asked.append((name, publisher))
        return [(f"Maker.App_{version}_x64__pub", str(root)) for version, root in store.items()]

    programs = DesktopPrograms(packages=packages, ask=app.ask)
    kind = dataclasses.replace(app.kind, desktop=dataclasses.replace(app.kind.desktop, packages=(("Maker.App", "pub", "program"),)))
    copy = programs.look(kind)
    assert (copy.path, copy.version) == (str(store["26.10.0"] / "program"), "1.8.0") and asked == [("Maker.App", "pub")]
    # It may not be run by others: what lies elsewhere is.
    for version in ("26.2.0", "26.10.0"):
        app.says[str(store[version] / "program")] = ""
    assert DesktopPrograms(packages=packages, ask=app.ask).look(kind).path == loose


def test_the_apps_of_the_store_are_read_from_what_windows_noted_of_them(monkeypatch: pytest.MonkeyPatch) -> None:
    noted: dict[str, str | None] = {
        "Maker.App_1.2.0_x64__pub": "C:\\Apps\\Maker.App_1.2.0", "Maker.App_1.3.0_x64__pub": None,
        "Maker.App_9.0.0_x64__somebodyelse": "C:\\Elsewhere", "Maker.AppRuntime_9.0.0_x64__pub": "C:\\Runtime",
    }

    class Key:
        def __init__(self, name: str) -> None:
            self.name = name

        def __enter__(self) -> "Key":
            return self

        def __exit__(self, *_exc: Any) -> None: ...

    def value(key: Key, name: str) -> tuple[Any, int]:
        assert name == "PackageRootFolder"
        if noted[key.name] is None:
            raise FileNotFoundError(name)
        return noted[key.name], 1

    fake = types.SimpleNamespace(
        HKEY_CURRENT_USER="user", OpenKey=lambda _above, name: Key(name), QueryInfoKey=lambda _key: (len(noted), 0, 0),
        EnumKey=lambda _key, index: list(noted)[index], QueryValueEx=value,
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winreg", fake)
    assert store_package("Maker.App", "pub") == [("Maker.App_1.2.0_x64__pub", "C:\\Apps\\Maker.App_1.2.0")]

    def none(*_args: Any) -> Any:
        raise FileNotFoundError

    fake.OpenKey = none
    assert store_package("Maker.App", "pub") == []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "winreg", None)
    assert store_package("Maker.App", "pub") == []


def test_a_program_is_really_asked(tmp_path: Path) -> None:
    here = Path(sys.executable)
    kind = dataclasses.replace(ADAPTED, desktop=Desktop(min_version="3.0.0", places=((str(here.parent), here.name),)))
    copy = DesktopPrograms(packages=lambda *_app: []).look(kind)
    assert copy.path == str(here) and copy.version == ".".join(map(str, sys.version_info[:3])) and copy.fits


@pytest.mark.parametrize(("kind_id", "variable", "files", "expected"), [
    ("claude-code", "LOCALAPPDATA", ["Claude-Data/claude_x1/claude-code/2.1.355/ab/claude.exe", "Claude-Data/claude_x1/claude-code/2.1.358/cd/claude.exe"], 1),
    ("codex", "LOCALAPPDATA", ["OpenAI/Codex/bin/codex.exe", "OpenAI/Codex/bin/ab12/codex.exe"], 1),
    ("claude-code", "HOME", ["Library/Application Support/Claude/claude-code/2.1.358/claude.app/Contents/MacOS/claude"], 0),
    ("claude-code", "HOME", [".config/Claude/claude-code/2.1.358/claude"], 0),
])
def test_what_is_written_down_of_the_catalog_finds_them_as_they_lie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind_id: str, variable: str, files: list[str], expected: int,
) -> None:
    if variable == "LOCALAPPDATA" and os.name != "nt":
        pytest.skip("a place of Windows")
    for name in ("LOCALAPPDATA", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / ("home" if name != "LOCALAPPDATA" else "local")))
    root = tmp_path / ("local" if variable == "LOCALAPPDATA" else "home")
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"program")
    copy = DesktopPrograms(packages=lambda *_app: [], ask=lambda *_how: "9.9.9").look(KINDS[kind_id])
    assert Path(copy.path) == root / files[expected]


def test_what_is_written_down_is_of_kinds_whose_adapter_can_be_told_where_it_is() -> None:
    with_one = {kind.id: kind.desktop for kind in KINDS.values() if kind.desktop is not None}
    assert set(with_one) == {"codex", "claude-code"}
    for kind_id, desktop in with_one.items():
        release = table.RELEASES[kind_id]
        assert release.script and release.variable and new_enough(release.engine, desktop.min_version)
        required = KINDS[kind_id].requires
        assert required is None or required.min_version == desktop.min_version


# -- installing its adapter ----------------------------------------------------------


def _with(maker: Maker, root: Path, app: App) -> AgentPrograms:
    return maker.programs(root, desktop=app.programs)


async def test_the_adapter_alone_is_fetched_and_drives_the_program_where_it_lies(tmp_path: Path, maker: Maker, app: App) -> None:
    path = app.brings("1.7.0")
    programs = _with(maker, tmp_path / "agents", app)
    before = programs.state(app.kind)
    adapter, large = maker.releases["adapted"].common, maker.releases["adapted"].platforms[TAG][0]
    node = maker.node[1][TAG]
    # Both ways are told of, each with its own size.
    assert before["desktop"] == {
        "version": "1.7.0", "fits": True, "signs_in_apart": False, "download_bytes": sum(item.size for item in adapter) + node.size,
        "unpacked_bytes": sum(item.unpacked for item in adapter) + node.unpacked,
    }
    assert before["download_bytes"] == before["desktop"]["download_bytes"] + large.size and before["version"] == "1.5.0"

    told: list[tuple[int, int]] = []
    assert await programs.install(app.kind, lambda done, total: told.append((done, total)), desktop=True) is True
    assert not [url for url in maker.asked if "program" in url] and told[-1] == (before["desktop"]["download_bytes"],) * 2
    directory = tmp_path / "agents" / "adapted" / "2.0.0_desktop"
    found = programs.found(app.kind)
    assert found.command == (
        str(tmp_path / "agents" / "node" / "24.1.0" / NODE), str(directory / "node_modules" / "@maker" / "adapter" / "dist" / "index.js"),
    )
    # Kept from updating itself, as any the host installed.
    assert found.env == {"PROGRAM_PATH": path, "NO_UPDATES": "1"} and found.settings == {"update": False}
    assert found.managed and found.desktop == path and found.version == "1.7.0"
    after = programs.state(app.kind)
    assert (after["installed"], after["adapter"], after["update"]) == ("1.7.0", True, False)
    assert await programs.install(app.kind, desktop=True) is False
    # It is all the host's own that goes: the program of the app is not touched.
    await programs.uninstall(app.kind)
    assert programs.found(app.kind) is None and Path(path).is_file() and _directories(tmp_path / "agents") == {"download": [], "node": []}


async def test_the_next_session_is_in_the_one_the_app_has_by_then(tmp_path: Path, maker: Maker, app: App) -> None:
    first = app.brings("1.7.0")
    driver = AcpKindDriver(app.kind, search=[], programs=_with(maker, tmp_path / "agents", app))
    await driver.install(_idle, desktop=True)
    began_with = driver.launch()
    assert began_with.env["PROGRAM_PATH"] == first and not driver.superseded(began_with)
    # The app updated itself. A process that holds many sessions would start the next in the one that is gone.
    second = app.brings("1.8.0")
    app.drops(first)
    assert driver.superseded(began_with)
    after = driver.launch()
    assert after.env["PROGRAM_PATH"] == second and after.version == "1.8.0" and not driver.superseded(after)
    assert driver.install_state()["installed"] == "1.8.0" and (await driver.status())["path"] == second
    # Another build of the host has another adapter: that is the same way anew.
    maker.releases["adapted"] = maker.adapted("2.1.0", "1.9.0")
    later = AcpKindDriver(app.kind, search=[], programs=_with(maker, tmp_path / "agents", app))
    assert later.install_state()["update"] is True and later.launch().version == "1.8.0"
    await later.install(_idle, desktop=True)
    assert later.superseded(after) and later.install_state()["update"] is False
    assert _directories(tmp_path / "agents")["adapted"] == ["2.1.0_desktop"]


@pytest.mark.parametrize("left", ["nothing", "silent", "old"])
async def test_without_the_program_it_says_so_and_works_again_once_that_is_back(
    tmp_path: Path, maker: Maker, app: App, left: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = app.brings("1.7.0")
    driver = AcpKindDriver(app.kind, search=[str(tmp_path / "bin")], programs=_with(maker, tmp_path / "agents", app))
    await driver.install(_idle, desktop=True)
    began_with = driver.launch()
    app.drops(path)
    if left != "nothing":
        app.brings("1.8.0", says="" if left == "silent" else "1.2.0")
    with pytest.raises(AcpUnavailable) as refused:
        driver.launch()
    expected = {"code": "runtime_desktop_gone", "have": None, "need": None} if left != "old" else {
        "code": "runtime_too_old", "have": "1.2.0", "need": "1.4.0",
    }
    assert refused.value.code == expected["code"]
    fitness = driver.fitness()
    assert fitness["problem"] == {"program": "Adapted", **expected} and not fitness["managed"] and fitness["installable"]
    # Nothing to replace what still runs, and nothing thrown away: what is left to do is to install it whole.
    assert not driver.superseded(began_with)
    state = driver.install_state()
    # (It is there still, for the user to remove.)
    assert state["installed"] is None and state["adapter"] is True and state["download_bytes"] > 0
    assert state["desktop"] == ({
        "version": "1.2.0", "fits": False, "signs_in_apart": False, "download_bytes": None, "unpacked_bytes": None,
    } if left == "old" else None)
    await driver.prepare(_Runtime(session_ids=[], process_ids=[]), None)
    assert _directories(tmp_path / "agents")["adapted"] == ["2.0.0_desktop"]
    # One of the user's own is used meanwhile.
    _program(tmp_path / "bin", "nowhere-adapter", "nowhere-adapter 2.0.0")
    _program(tmp_path / "bin", "nowhere-program", "1.6.0")
    monkeypatch.setattr("nekopower.acp.catalog._node_fits", lambda *_how: None)
    assert "2.0.0" in driver.launch().version and driver.fitness()["managed"] is False
    back = app.brings("1.9.0")
    assert driver.launch().env["PROGRAM_PATH"] == back


async def test_once_the_program_is_gone_the_next_session_is_in_the_users_own(
    tmp_path: Path, maker: Maker, app: App, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("nekopower.acp.catalog._node_fits", lambda *_how: None)
    _program(tmp_path / "bin", "nowhere-adapter", "nowhere-adapter 2.0.0")
    _program(tmp_path / "bin", "nowhere-program", "1.6.0")
    path = app.brings("1.7.0")
    driver = AcpKindDriver(app.kind, search=[str(tmp_path / "bin")], programs=_with(maker, tmp_path / "agents", app))
    await driver.install(_idle, desktop=True)
    began_with = driver.launch()
    assert began_with.env["PROGRAM_PATH"] == path and not driver.superseded(began_with)
    app.drops(path)
    # A process that holds many sessions would start the next in what is gone, though there is another.
    assert driver.superseded(began_with)
    after = driver.launch()
    assert "2.0.0" in after.version and not driver.superseded(after)
    # Back in the one of the app once that has it again.
    app.brings("1.9.0")
    assert driver.superseded(after)


async def test_it_is_not_fetched_whole_where_the_program_went_after_the_page_was_drawn(tmp_path: Path, maker: Maker, app: App) -> None:
    programs = _with(maker, tmp_path, app)
    for version in (None, "1.2.0"):
        if version:
            app.brings(version)
        with pytest.raises(AcpUnavailable) as refused:
            await programs.install(app.kind, desktop=True)
        assert refused.value.code == "runtime_desktop_gone" and maker.asked == [] and programs.state(app.kind)["doing"] is None


async def test_a_disk_without_room_for_the_archive_of_node_is_said_before_anything_is_fetched(
    tmp_path: Path, maker: Maker, app: App, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app.brings("1.7.0")
    programs = _with(maker, tmp_path, app)
    common, node = maker.releases["adapted"].common, maker.node[1][TAG]
    # Without the program itself the Node is the largest there is to fetch, and lies beside what is in it as well.
    node = maker.node[1][TAG] = dataclasses.replace(node, size=max(item.size for item in common) + 1000)
    need = node.size + node.unpacked + sum(item.unpacked for item in common)
    usage = types.SimpleNamespace(free=need - 1)
    monkeypatch.setattr("nekopower.acp.install.shutil.disk_usage", lambda _path: usage)
    with pytest.raises(AcpUnavailable) as refused:
        await programs.install(app.kind, desktop=True)
    assert refused.value.code == "runtime_install_disk" and refused.value.facts["short"] == 1 and maker.asked == []


async def test_one_installed_whole_goes_before_it_and_the_adapter_goes_then(tmp_path: Path, maker: Maker, app: App) -> None:
    path = app.brings("1.7.0")
    driver = AcpKindDriver(app.kind, search=[], programs=_with(maker, tmp_path, app))
    await driver.install(_idle, desktop=True)
    began_with = driver.launch()
    await driver.install(_idle)
    launch = driver.launch()
    assert launch.env["PROGRAM_PATH"] != path and launch.version == "1.5.0" and driver.superseded(began_with)
    assert _directories(tmp_path)["adapted"] == ["2.0.0_1.5.0"]
    state = driver.install_state()
    # That the app has one as well changes nothing for whoever has it whole.
    assert (state["installed"], state["adapter"], state["update"], state["desktop"]["fits"]) == ("1.5.0", False, False, True)
    status = await driver.status()
    assert status["managed"] and status["version"] == "1.5.0"


async def test_a_page_says_which_of_the_two_it_offered(tmp_path: Path, maker: Maker, app: App) -> None:
    from fastapi import FastAPI

    from app.agent_server.api_console import TOKEN_HEADER, build_console_router

    host = _Host(AcpKindDriver(app.kind, search=[], programs=_with(maker, tmp_path / "agents", app)))

    async def get_host() -> Any:
        return host

    served = FastAPI()
    served.include_router(build_console_router(get_host, lambda: "token"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=served), base_url="http://agent.test", headers={TOKEN_HEADER: "token"},
    ) as client:
        async def install(**payload: Any) -> dict[str, Any]:
            await client.post("/console/runtimes/adapted/install", json=payload or None)
            return await _until(client, lambda told: not told["installing"], "adapted")

        assert (await install(desktop=True))["install_problem"] == {"code": "runtime_desktop_gone", "desktop": True}
        app.brings("1.7.0")
        told = await install(desktop=True)
        assert told["install"]["adapter"] is True and told["install"]["installed"] == "1.7.0" and told["install_problem"] is None
        told = await install()
        assert told["install"]["adapter"] is False and told["install"]["installed"] == "1.5.0"
