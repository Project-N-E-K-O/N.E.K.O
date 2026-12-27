"""Having the host install an agent of another maker (``nekopower/acp/install.py``). Nothing is downloaded: the packages are made up here."""

from __future__ import annotations

import ast
import asyncio
import base64
import dataclasses
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import threading
import zipfile
from collections import namedtuple
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest

from nekopower.acp import install as install_module
from nekopower.acp import releases as table
from nekopower.acp.catalog import KINDS, Cautious, Detect, Kind, Requires, new_enough
from nekopower.acp.errors import AcpUnavailable
from nekopower.acp.install import INSTALLED_FILE, AgentPrograms
from nekopower.acp.provider import AcpKindDriver, catalog_drivers
from nekopower.acp.releases import NodeBuild, Package, Release

REPOSITORY = Path(__file__).resolve().parents[3]
TAG = "win-x64" if os.name == "nt" else "linux-x64"
NODE = "node.exe" if os.name == "nt" else "node"
FIRST, SECOND = (httpx.URL(host).host for host in table.NPM_HOSTS)


def _tgz(files: dict[str, bytes], top: str = "package") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        for name, data in files.items():
            member = tarfile.TarInfo(f"{top}/{name}")
            member.size = len(data)
            bundle.addfile(member, io.BytesIO(data))
    return buffer.getvalue()


def _node(version: str) -> tuple[str, bytes]:
    if os.name != "nt":
        name = f"node-v{version}-linux-x64"
        return f"{name}.tar.gz", _tgz({"bin/node": b"node " + version.encode(), "LICENSE": b"MIT", "bin/npm": b"not kept"}, name)
    name = f"node-v{version}-win-x64"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for inside, data in {"node.exe": b"node " + version.encode(), "LICENSE": b"MIT", "npm.cmd": b"not kept"}.items():
            bundle.writestr(f"{name}/{inside}", data)
    return f"{name}.zip", buffer.getvalue()


class Maker:
    """Two registries and the site of Node, with what is published there, and what of it a build of the host has written down."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        # What a host does instead of delivering, by host or by whole address.
        self.instead: dict[str, Any] = {}
        self.asked: list[str] = []
        self.node = self.publish_node("24.1.0")
        self.releases = {"adapted": self.adapted("2.0.0", "1.5.0"), "plain": self.plain("3.1.0")}

    def package(self, name: str, version: str, files: dict[str, bytes]) -> Package:
        data = _tgz({"package.json": b"{}", **files})
        package = Package(
            name, version, size=len(data), unpacked=sum(map(len, files.values())),
            integrity="sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode(),
        )
        self.files[package.path] = data
        return package

    def publish_node(self, version: str) -> tuple[str, dict[str, NodeBuild]]:
        name, data = _node(version)
        self.files[f"v{version}/{name}"] = data
        return version, {TAG: NodeBuild(name, size=len(data), unpacked=10, sha256=hashlib.sha256(data).hexdigest())}

    def adapted(self, version: str, engine: str, **more: Any) -> Release:
        adapter = self.package("@maker/adapter", version, {"dist/index.js": b"// adapter"})
        library = self.package("library", "1.0.0", {"index.js": b"// library"})
        program = self.package("@maker/program", f"{engine}-{TAG}", {"bin/program": b"program " + engine.encode()})
        return Release(
            version=version, engine=engine, common=(adapter, library), platforms={TAG: (program, "bin/program")},
            script="@maker/adapter/dist/index.js", variable="PROGRAM_PATH", env={"NO_UPDATES": "1"}, settings={"update": False}, **more,
        )

    def plain(self, version: str) -> Release:
        return Release(version=version, platforms={TAG: (self.package("@other/cli", version, {"bin/cli": b"cli"}), "bin/cli")})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.asked.append(url)
        answer = self.instead.get(url, self.instead.get(request.url.host))
        if answer is None:
            path = request.url.path.lstrip("/").removeprefix("dist/").removeprefix("-/binary/node/")
            answer = self.files.get(path, 404)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.AsyncByteStream):
            return httpx.Response(200, stream=answer)
        return httpx.Response(answer) if isinstance(answer, int) else httpx.Response(200, content=answer)

    def programs(self, root: Path, **more: Any) -> AgentPrograms:
        return AgentPrograms(
            root, releases=self.releases, node=self.node, transport=httpx.MockTransport(self), tag=lambda: TAG, **more,
        )


ADAPTED = Kind(
    id="adapted", display="Adapted", detect=Detect(names=("nowhere-adapter",), places=()), min_version="1.9.0", needs_node="22.0.0",
    requires=Requires(detect=Detect(names=("nowhere-program",)), min_version="1.4.0", variable="PROGRAM_PATH"),
    cautious=Cautious(settings=("ADAPTED_CONFIG", lambda workdir: {"asks": True})),
)
PLAIN = Kind(id="plain", display="Plain", detect=Detect(names=("nowhere-cli",)), args=("acp",), min_version="3.0.0")


@pytest.fixture
def maker() -> Maker:
    return Maker()


async def _idle(then: Any = None, *, clear: Any = None) -> bool:
    """The host with nobody in the runtime."""
    del clear
    if then is not None:
        await then()
    return True


async def _in_use(then: Any = None, *, clear: Any = None) -> bool:
    del then, clear
    return False


class _Runtime:
    """What a driver looks at of the runtime it makes ready."""

    def __init__(self, session_ids: list[str], process_ids: list[int]) -> None:
        self.session_ids, self.process_ids, self.prepared = session_ids, process_ids, 0

    async def prepare(self, _model: Any) -> None:
        self.prepared += 1


class _Book:
    """The accounts of a kind: one, as a test has it."""

    def __init__(self, state: str) -> None:
        self.state = state

    async def accounts(self, _runtime: str) -> list[Any]:
        return [namedtuple("account", "state")(self.state)]


def _tree(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def _directories(root: Path) -> dict[str, list[str]]:
    return {item.name: sorted(each.name for each in item.iterdir()) for item in root.iterdir() if item.is_dir()}


# -- installing ---------------------------------------------------------------


async def test_what_is_installed_is_what_was_written_down_and_how_it_is_started(tmp_path: Path, maker: Maker) -> None:
    programs = maker.programs(tmp_path)
    told: list[tuple[int, int]] = []
    before = programs.state(ADAPTED)
    assert before["can"] and before["installed"] is None and before["doing"] is None and before["version"] == "1.5.0"

    assert await programs.install(ADAPTED, lambda done, total: told.append((done, total))) is True

    directory = tmp_path / "adapted" / "2.0.0_1.5.0"
    assert _tree(directory) == sorted([
        INSTALLED_FILE, "node_modules/library/index.js", "node_modules/library/package.json",
        "node_modules/@maker/adapter/dist/index.js", "node_modules/@maker/adapter/package.json",
        "node_modules/@maker/program/bin/program", "node_modules/@maker/program/package.json",
    ])
    # Of Node its program and its licence, and no npm; nothing is left of the fetching.
    assert _tree(tmp_path / "node") == sorted([f"24.1.0/{NODE}", "24.1.0/LICENSE"]) and _tree(tmp_path / "download") == []
    found = programs.found(ADAPTED)
    program = str(directory / "node_modules" / "@maker" / "program" / "bin" / "program")
    assert found.command == (
        str(tmp_path / "node" / "24.1.0" / NODE), str(directory / "node_modules" / "@maker" / "adapter" / "dist" / "index.js"),
    )
    assert found.env == {"PROGRAM_PATH": program, "NO_UPDATES": "1"} and found.settings == {"update": False}
    assert found.managed and found.version == "1.5.0"
    if os.name != "nt":
        assert os.access(program, os.X_OK) and os.access(found.command[0], os.X_OK)
    # Told of all of it as of one, Node counted in, and never backwards.
    assert told[-1] == (before["download_bytes"], before["download_bytes"]) and [done for done, _ in told] == sorted(done for done, _ in told)
    after = programs.state(ADAPTED)
    assert after["installed"] == "1.5.0" and after["update"] is False and after["doing"] is None
    asked = len(maker.asked)
    assert await programs.install(ADAPTED) is False and len(maker.asked) == asked


async def test_the_node_two_of_them_run_on_is_fetched_once_and_one_that_needs_none_gets_none(tmp_path: Path, maker: Maker) -> None:
    second = dataclasses.replace(ADAPTED, id="second")
    maker.releases["second"] = maker.releases["adapted"]
    programs = maker.programs(tmp_path)
    await programs.install(PLAIN)
    assert not (tmp_path / "node").exists()
    whole = programs.state(ADAPTED)["download_bytes"]
    await asyncio.gather(programs.install(ADAPTED), programs.install(second))
    assert len([url for url in maker.asked if "/v24.1.0/" in url]) == 1
    assert programs.found(ADAPTED).command[0] == programs.found(second).command[0]
    # What there is to fetch is said without what is there.
    maker.releases["third"] = maker.releases["adapted"]
    assert programs.state(dataclasses.replace(ADAPTED, id="third"))["download_bytes"] == whole - maker.node[1][TAG].size


async def test_a_host_that_fails_is_followed_by_the_next(tmp_path: Path, maker: Maker) -> None:
    maker.instead[FIRST] = httpx.ConnectTimeout("slow")
    programs = maker.programs(tmp_path)
    await programs.install(PLAIN)
    assert [httpx.URL(url).host for url in maker.asked] == [FIRST, SECOND] and programs.found(PLAIN)


class _Holding(httpx.AsyncByteStream):
    """Sends a piece, and then nothing till it is given up."""

    def __init__(self) -> None:
        self.sent = asyncio.Event()

    async def __aiter__(self):
        yield b"x" * 4
        self.sent.set()
        await asyncio.Event().wait()


@pytest.mark.parametrize(("instead", "code"), [
    (httpx.ConnectError("no network"), "runtime_install_network"),
    (503, "runtime_install_network"),
    (b"another file", "runtime_install_mismatch"),
])
async def test_what_did_not_come_as_it_was_written_down_leaves_nothing(tmp_path: Path, maker: Maker, instead: Any, code: str) -> None:
    program = maker.releases["adapted"].platforms[TAG][0]
    for host in table.NPM_HOSTS:
        maker.instead[f"{host}/{program.path}"] = instead
    programs = maker.programs(tmp_path)
    with pytest.raises(AcpUnavailable) as refused:
        await programs.install(ADAPTED)
    assert refused.value.code == code and program.name in str(refused.value)
    assert programs.found(ADAPTED) is None and not (tmp_path / "adapted").exists() and _tree(tmp_path / "download") == []
    # But for the Node, which came whole: the next try has that much less to fetch.
    assert _tree(tmp_path / "node") and programs.state(ADAPTED)["doing"] is None
    maker.instead.clear()
    assert await programs.install(ADAPTED) and len([url for url in maker.asked if "/v24.1.0/" in url]) == 1


async def test_a_file_with_the_right_size_and_other_bytes_is_refused(tmp_path: Path, maker: Maker) -> None:
    package = maker.releases["plain"].platforms[TAG][0]
    data = bytearray(maker.files[package.path])
    data[len(data) // 2] ^= 0xFF
    maker.files[package.path] = bytes(data)
    with pytest.raises(AcpUnavailable) as refused:
        await maker.programs(tmp_path).install(PLAIN)
    assert refused.value.code == "runtime_install_mismatch" and len(maker.asked) == 2


async def test_given_up_it_leaves_nothing_and_can_be_begun_again(tmp_path: Path, maker: Maker) -> None:
    holding = _Holding()
    path = maker.releases["plain"].platforms[TAG][0].path
    maker.instead[f"{table.NPM_HOSTS[0]}/{path}"] = holding
    programs = maker.programs(tmp_path)
    task = asyncio.create_task(programs.install(PLAIN))
    await holding.sent.wait()
    assert programs.state(PLAIN)["doing"]["total_bytes"] == maker.releases["plain"].platforms[TAG][0].size
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _tree(tmp_path) == [] and programs.state(PLAIN)["doing"] is None
    maker.instead.clear()
    assert await programs.install(PLAIN) and programs.found(PLAIN)


async def test_given_up_while_its_file_is_being_opened_it_leaves_none_open(tmp_path: Path, maker: Maker, monkeypatch: pytest.MonkeyPatch) -> None:
    from nekopower import downloads

    opening, may_open, opened = threading.Event(), threading.Event(), []

    def slowly(path: Any, mode: str) -> Any:
        opening.set()
        assert may_open.wait(20)
        opened.append(open(path, mode))
        return opened[-1]

    monkeypatch.setattr(downloads, "open", slowly, raising=False)
    task = asyncio.create_task(maker.programs(tmp_path).install(PLAIN))
    await asyncio.to_thread(opening.wait, 20)
    task.cancel()
    may_open.set()
    with pytest.raises(asyncio.CancelledError) as given_up:
        await task
    # Closed by the one that opened it, not once nobody holds it any more (which what was raised may do for a while).
    assert given_up and opened[0].closed and _tree(tmp_path) == []


async def test_a_disk_with_no_room_is_said_before_anything_is_fetched(tmp_path: Path, maker: Maker, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage(10, 10, 5))
    with pytest.raises(AcpUnavailable) as refused:
        await maker.programs(tmp_path).install(PLAIN)
    package = maker.releases["plain"].platforms[TAG][0]
    assert refused.value.code == "runtime_install_disk" and refused.value.facts["short"] == package.size + package.unpacked - 5
    assert maker.asked == []


@pytest.mark.parametrize(("error", "code"), [
    (OSError(28, "No space left on device"), "runtime_install_disk"),
    (PermissionError(13, "in use"), "runtime_install_busy"),
    (OSError(5, "I/O error"), "runtime_install_failed"),
])
async def test_what_goes_wrong_with_the_files_is_told_apart(
    tmp_path: Path, maker: Maker, monkeypatch: pytest.MonkeyPatch, error: OSError, code: str,
) -> None:
    def fails(*args: Any) -> None:
        raise error

    monkeypatch.setattr(install_module, "unpack_npm", fails)
    with pytest.raises(AcpUnavailable) as refused:
        await maker.programs(tmp_path).install(PLAIN)
    assert refused.value.code == code and _tree(tmp_path) == []


async def test_a_package_that_leads_out_of_itself_or_lacks_its_program_is_not_put_in_place(tmp_path: Path, maker: Maker) -> None:
    out = maker.package("@other/cli", "4.0.0", {"../../../escaped.txt": b"x", "bin/cli": b"cli"})
    none = maker.package("@other/cli", "5.0.0", {"bin/another": b"cli"})
    for version, package in (("4.0.0", out), ("5.0.0", none)):
        maker.releases["plain"] = Release(version=version, platforms={TAG: (package, "bin/cli")})
        with pytest.raises(AcpUnavailable) as refused:
            await maker.programs(tmp_path / "agents").install(PLAIN)
        assert refused.value.code == "runtime_install_failed"
    assert _tree(tmp_path) == []


async def test_one_that_is_not_made_for_this_computer_is_not_offered(tmp_path: Path, maker: Maker) -> None:
    programs = AgentPrograms(tmp_path, releases=maker.releases, node=maker.node, transport=httpx.MockTransport(maker), tag=lambda: None)
    assert programs.state(PLAIN) == {
        "can": False, "version": "3.1.0", "download_bytes": None, "unpacked_bytes": None, "desktop": None,
        "installed": None, "adapter": False, "update": False, "doing": None,
    }
    with pytest.raises(AcpUnavailable) as refused:
        await programs.install(PLAIN)
    assert refused.value.code == "runtime_install_platform" and maker.asked == []


async def test_half_a_program_is_not_taken_for_one_and_goes_with_the_next_try(tmp_path: Path, maker: Maker) -> None:
    programs = maker.programs(tmp_path)
    await programs.install(PLAIN)
    directory = tmp_path / "plain" / "3.1.0"
    # Taken away by a virus scanner; and what a run that was cut off left.
    (directory / "node_modules" / "@other" / "cli" / "bin" / "cli").unlink()
    (tmp_path / "download" / "plain-cut-off").mkdir()
    (tmp_path / "download" / "plain-cut-off" / "package.tgz").write_bytes(b"half")
    assert programs.found(PLAIN) is None and programs.state(PLAIN)["installed"] is None
    assert await programs.install(PLAIN) is True
    assert programs.found(PLAIN) and _tree(tmp_path / "download") == []
    # What is written down of it does not lead anywhere else.
    noted = json.loads((directory / INSTALLED_FILE).read_text(encoding="utf-8"))
    (tmp_path / "elsewhere").write_bytes(b"x")
    (directory / INSTALLED_FILE).write_text(json.dumps({**noted, "program": "../../elsewhere"}), encoding="utf-8")
    assert programs.found(PLAIN) is None


# -- another version, and removing ----------------------------------------------


async def test_the_one_before_is_used_till_the_new_one_is_there_and_goes_once_nobody_is_in_it(tmp_path: Path, maker: Maker) -> None:
    old = AcpKindDriver(ADAPTED, search=[], programs=maker.programs(tmp_path))
    await old.install(_idle)
    # The next build of the host has other versions, of Node too.
    maker.releases["adapted"], maker.node = maker.adapted("2.1.0", "1.6.0"), maker.publish_node("24.2.0")
    driver = AcpKindDriver(ADAPTED, search=[], programs=maker.programs(tmp_path))
    state = driver.install_state()
    assert driver.installed() and state["installed"] == "1.5.0" and state["update"] is True and state["version"] == "1.6.0"

    # Somebody works in it: the new one is there at once for whoever comes next, and the old one stays.
    began_with = driver.launch()
    assert began_with.version == "1.5.0" and not driver.superseded(began_with)
    await driver.install(_in_use)
    assert driver.launch().version == "1.6.0" and driver.install_state()["update"] is False
    # What was started before is told from what is started now, by the runtime as well.
    assert driver.superseded(began_with) and not driver.superseded(driver.launch())
    assert driver.create(lambda _event: None, None)._superseded == driver.superseded
    both = {"adapted": ["2.0.0_1.5.0", "2.1.0_1.6.0"], "node": ["24.1.0", "24.2.0"], "download": []}
    assert _directories(tmp_path) == both

    # It goes as the next is given work, once nobody is in it and nothing of it runs.
    runtime = _Runtime(session_ids=["s1"], process_ids=[])
    await driver.prepare(runtime, None)
    runtime.session_ids, runtime.process_ids = [], [4711]
    await driver.prepare(runtime, None)
    assert _directories(tmp_path) == both
    runtime.process_ids = []
    # Not where another is being installed: that takes minutes, and whoever is given work does not wait for it.
    async with driver._programs._locks["adapted"]:
        await asyncio.wait_for(driver.prepare(runtime, None), 5)
    assert _directories(tmp_path) == both and runtime.prepared == 3
    # Nor for the Node another kind is having fetched: what is its own goes, and the Node with the next.
    async with driver._programs._node_lock:
        await asyncio.wait_for(driver.prepare(runtime, None), 5)
    assert _directories(tmp_path) == {**both, "adapted": ["2.1.0_1.6.0"]} and runtime.prepared == 4
    await driver.prepare(runtime, None)
    assert _directories(tmp_path) == {"adapted": ["2.1.0_1.6.0"], "node": ["24.2.0"], "download": []} and runtime.prepared == 5


async def test_what_an_update_left_stays_while_somebody_signs_in(tmp_path: Path, maker: Maker) -> None:
    await maker.programs(tmp_path).install(ADAPTED)
    maker.releases["adapted"] = maker.adapted("2.1.0", "1.6.0")
    book = _Book("signing_in")
    driver = AcpKindDriver(ADAPTED, search=[], programs=maker.programs(tmp_path), accounts=book)
    # Nobody works in it; the window the user signs in in runs the one before.
    await driver.install(_idle)
    assert _directories(tmp_path)["adapted"] == ["2.0.0_1.5.0", "2.1.0_1.6.0"]
    book.state = "ok"
    await driver.prepare(_Runtime(session_ids=[], process_ids=[]), None)
    assert _directories(tmp_path)["adapted"] == ["2.1.0_1.6.0"]


async def test_one_of_ours_that_is_older_than_is_taken_is_not_used(tmp_path: Path, maker: Maker) -> None:
    await maker.programs(tmp_path).install(ADAPTED)
    programs = maker.programs(tmp_path)
    assert programs.found(dataclasses.replace(ADAPTED, min_version="2.0.1")) is None
    newer = dataclasses.replace(ADAPTED.requires, min_version="1.5.1")
    assert programs.found(dataclasses.replace(ADAPTED, requires=newer)) is None and programs.found(ADAPTED)


async def test_removing_is_refused_while_somebody_is_in_it_and_takes_the_node_with_the_last_that_needs_it(tmp_path: Path, maker: Maker) -> None:
    maker.releases["second"] = maker.releases["adapted"]
    programs = maker.programs(tmp_path)
    driver, second = (AcpKindDriver(kind, search=[], programs=programs) for kind in (ADAPTED, dataclasses.replace(ADAPTED, id="second")))
    await driver.install(_idle)
    await second.install(_idle)
    with pytest.raises(AcpUnavailable) as refused:
        await driver.uninstall(_in_use)
    assert refused.value.code == "runtime_in_use" and driver.installed()
    await driver.uninstall(_idle)
    assert not driver.installed() and second.installed() and _directories(tmp_path)["node"] == ["24.1.0"]
    await second.uninstall(_idle)
    assert _tree(tmp_path) == []
    # Nothing there is nothing to remove.
    await driver.uninstall(_idle)


async def test_neither_installing_nor_removing_waits_for_the_node_of_another(tmp_path: Path, maker: Maker) -> None:
    driver = AcpKindDriver(PLAIN, search=[], programs=maker.programs(tmp_path))
    for work, there in ((driver.install, True), (driver.uninstall, False)):
        async with driver._programs._node_lock:
            # (Not given up where it waits: it goes on to its end all the same.)
            task = asyncio.ensure_future(work(_idle))
            await asyncio.wait({task}, timeout=5)
            in_time = task.done()
        await task
        assert in_time and driver.installed() is there


@pytest.mark.parametrize("again", [True, False])
async def test_what_could_not_be_removed_is_said_and_removed_at_the_next_try(
    tmp_path: Path, maker: Maker, monkeypatch: pytest.MonkeyPatch, again: bool,
) -> None:
    programs = maker.programs(tmp_path)
    await programs.install(PLAIN)
    removing = install_module.remove_path

    def held(path: Path, *, strict: bool = False) -> None:
        if not path.name.startswith("gone-"):
            return removing(path, strict=strict)
        if strict:
            raise PermissionError(13, "held")

    monkeypatch.setattr(install_module, "remove_path", held)
    for _ in range(2):
        with pytest.raises(AcpUnavailable) as refused:
            await programs.uninstall(PLAIN)
        # It is used no more, and some of it is there.
        assert refused.value.code == "runtime_install_busy" and programs.found(PLAIN) is None and _tree(tmp_path)
    # Somebody who does not try again: it goes with the next thing that is done here, whatever kind that is for.
    left = _tree(tmp_path)
    monkeypatch.setattr(install_module, "remove_path", removing)
    if again:
        await programs.uninstall(PLAIN)
        assert _tree(tmp_path) == []
    else:
        await programs.tidy(ADAPTED)
        assert left and _tree(tmp_path) == []


async def test_a_program_that_runs_all_the_same_is_left_whole(tmp_path: Path, maker: Maker, monkeypatch: pytest.MonkeyPatch) -> None:
    from utils import file_utils

    programs = maker.programs(tmp_path)
    await programs.install(PLAIN)
    before = _tree(tmp_path)

    def held(source: Any, target: Any) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(file_utils, "replace_with_busy_retry", held)
    with pytest.raises(AcpUnavailable) as refused:
        await programs.uninstall(PLAIN)
    assert refused.value.code == "runtime_install_busy" and _tree(tmp_path) == before and programs.found(PLAIN)


# -- which one is started ---------------------------------------------------------


async def test_ours_goes_before_the_users_own_and_without_it_theirs_is_used(tmp_path: Path, maker: Maker) -> None:
    from tests.unit.nekopower.test_acp_catalog import _program

    _program(tmp_path / "bin", "nowhere-cli", "nowhere-cli 3.0.5")
    driver = AcpKindDriver(PLAIN, search=[str(tmp_path / "bin")], programs=maker.programs(tmp_path / "agents"))
    assert driver.installed() and driver.fitness()["managed"] is False and driver.fitness()["installable"] is True
    await driver.install(_idle)
    launch = driver.launch()
    assert Path(launch.argv[0]).is_relative_to(tmp_path / "agents") and launch.argv[1:] == ("acp",)
    status = await driver.status()
    assert status["managed"] is True and status["install"]["installed"] == "3.1.0" and status["version"] == "3.1.0"
    await driver.uninstall(_idle)
    assert "3.0.5" in driver.launch().version and (await driver.status())["managed"] is False


async def test_it_is_kept_from_updating_itself_under_what_the_host_holds_it_to(tmp_path: Path, maker: Maker) -> None:
    driver = AcpKindDriver(ADAPTED, search=[], programs=maker.programs(tmp_path))
    await driver.install(_idle)
    launch = driver.launch()
    assert launch.env["NO_UPDATES"] == "1" and launch.settings == {"update": False}
    users = {"ADAPTED_CONFIG": json.dumps({"update": True, "asks": False, "theme": "dark"})}
    held = ADAPTED.cautious.settings_in(users, "", launch.settings)
    assert json.loads(held["ADAPTED_CONFIG"]) == {"update": False, "asks": True, "theme": "dark"}
    # What the user installed is theirs to have updated.
    assert json.loads(ADAPTED.cautious.settings_in(users, "")["ADAPTED_CONFIG"])["update"] is True


async def test_a_kind_the_host_does_not_install_says_so(tmp_path: Path, maker: Maker) -> None:
    other = dataclasses.replace(PLAIN, id="other")
    driver = AcpKindDriver(other, search=[], programs=maker.programs(tmp_path))
    assert driver.install_state() == {"can": False, "doing": None}
    for change in (driver.install, driver.uninstall):
        with pytest.raises(AcpUnavailable, match="left to the user"):
            await change(_idle)


# -- what is written down -----------------------------------------------------------


def test_the_table_is_of_kinds_there_are_and_of_versions_that_were_tried() -> None:
    assert set(table.RELEASES) == {"codex", "claude-code", "opencode"}
    for kind_id, release in table.RELEASES.items():
        kind = KINDS[kind_id]
        assert new_enough(release.version, kind.min_version) and release.name == Path(release.name).name
        assert kind.requires is None or new_enough(release.engine, kind.requires.min_version)
        seen = " ".join(item.version for item in kind.verified)
        assert release.version in seen and release.engine in seen
        assert set(release.platforms) == set(table.NODE_BUILDS)
        assert bool(release.script) == bool(kind.needs_node) == bool(release.variable)
        if release.script:
            assert any(release.script.startswith(f"{package.name}/") for package in release.common)
            assert new_enough(table.NODE_VERSION, kind.needs_node)
        if kind.requires is not None:
            assert release.variable == kind.requires.variable
        for tag in release.platforms:
            for package in release.packages(tag):
                assert re.fullmatch(r"(@[a-z0-9-]+/)?[a-z0-9-]+", package.name) and re.fullmatch(r"\d+\.\d+\.\d+(-[a-z0-9-]+)?", package.version)
                assert len(package.digest) == 128 and 0 < package.size < package.unpacked
            assert release.platforms[tag][1].endswith(".exe") == tag.startswith("win-")
    for tag, build in table.NODE_BUILDS.items():
        assert re.fullmatch(r"[0-9a-f]{64}", build.sha256) and f"-v{table.NODE_VERSION}-" in build.file
        assert build.file.endswith(".zip") == tag.startswith("win-")
    assert all(host.startswith("https://") for host in (*table.NPM_HOSTS, *table.NODE_HOSTS))


@pytest.mark.parametrize(("status", "headers", "size"), [
    (206, {"Content-Range": "bytes 0-0/4711"}, 4711), (200, {"Content-Length": "4711"}, 4711), (200, {}, 5),
])
def test_how_large_a_file_is_can_be_told_whatever_a_host_makes_of_the_question(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str], size: int,
) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("check_agent_releases", Path(__file__).parents[3] / "scripts" / "check_agent_releases.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    class Answer(io.BytesIO):
        def read(self, *asked: int) -> bytes:
            # Not where its size was told: it may be hundreds of megabytes.
            assert not headers
            return super().read(*asked)

    answer = Answer(b"12345")
    answer.status, answer.headers = status, headers
    monkeypatch.setattr(script.urllib.request, "urlopen", lambda *_args, **_more: answer)
    assert script.size_of("https://example.test/a.tgz") == size


def test_the_host_is_made_with_them_and_asks_nothing_as_it_starts(tmp_path: Path) -> None:
    drivers = {driver.name: driver for driver in catalog_drivers(programs_root=tmp_path / "agents")}
    assert {name for name, driver in drivers.items() if driver._programs is not None} == set(table.RELEASES)
    assert not (tmp_path / "agents").exists()


def test_only_the_console_has_anything_installed_or_removed() -> None:
    """No tool of a model leads there: nobody but the routes of the console calls it (and those want the token of the page)."""
    changing = {"install_runtime", "uninstall_runtime"}
    callers: dict[str, set[str]] = {}
    for part in ("app", "nekopower", "main_logic", "main_routers", "plugin", "brain", "memory", "utils"):
        for path in (REPOSITORY / part).rglob("*.py"):
            if "tests" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            if not any(name in text for name in (*changing, "AgentPrograms")):
                continue
            for node in ast.walk(ast.parse(text)):
                name = node.func if isinstance(node, ast.Call) else None
                called = name.attr if isinstance(name, ast.Attribute) else name.id if isinstance(name, ast.Name) else None
                if called in changing or called == "AgentPrograms":
                    callers.setdefault(called, set()).add(path.relative_to(REPOSITORY).as_posix())
    # (The host calls them itself for dsh, whose routes are the console's as well.)
    routes = {"app/agent_server/api_console.py", "nekopower/host/service.py"}
    assert callers == {"install_runtime": routes, "uninstall_runtime": routes, "AgentPrograms": {"nekopower/acp/provider.py"}}


# -- the console ---------------------------------------------------------------------


class _Host:
    """What the routes ask of the host about one runtime."""

    def __init__(self, driver: AcpKindDriver) -> None:
        self.driver = driver

    async def runtime_status(self, name: str) -> dict[str, Any]:
        if name != self.driver.name:
            raise LookupError(name)
        return {"name": name, "installation": await self.driver.status()}

    async def runtimes(self) -> dict[str, Any]:
        return {"default": "builtin", "runtimes": [{"name": self.driver.name, "installed": self.driver.installed()}]}

    async def runtime_install_state(self, name: str) -> dict[str, Any]:
        if name != self.driver.name:
            raise LookupError(name)
        return self.driver.install_state()

    async def install_runtime(self, name: str, on_progress: Any = None, *, desktop: bool = False) -> dict[str, Any]:
        await self.driver.install(_idle, on_progress, desktop=desktop)
        return await self.runtime_status(name)

    async def uninstall_runtime(self, name: str, *, purge: bool = False) -> dict[str, Any]:
        await self.driver.uninstall(_idle, purge=purge)
        return await self.runtime_status(name)


@pytest.fixture
async def console(tmp_path: Path, maker: Maker):
    from fastapi import FastAPI

    from app.agent_server.api_console import TOKEN_HEADER, build_console_router

    host = _Host(AcpKindDriver(PLAIN, search=[], programs=maker.programs(tmp_path / "agents")))

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: "token"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://agent.test", headers={TOKEN_HEADER: "token"},
    ) as client:
        yield client


async def _until(client: httpx.AsyncClient, what: Any, name: str = "plain") -> dict[str, Any]:
    async with asyncio.timeout(20):
        while not what(told := (await client.get(f"/console/runtimes/{name}/install")).json()):
            await asyncio.sleep(0.01)
    return told


async def test_a_page_is_told_how_far_it_is_and_can_give_it_up(
    console: httpx.AsyncClient, maker: Maker, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nekopower import downloads

    # What comes is taken piece by piece: here in pieces as small as what is sent.
    monkeypatch.setattr(downloads, "CHUNK_BYTES", 4)
    holding = _Holding()
    package = maker.releases["plain"].platforms[TAG][0]
    maker.instead[f"{table.NPM_HOSTS[0]}/{package.path}"] = holding
    begun = (await console.post("/console/runtimes/plain/install")).json()
    assert begun["runtimes"][0]["installing"] is True
    told = await _until(console, lambda told: (told["install"]["doing"] or {}).get("done_bytes"))
    assert told["installing"] and told["install"]["doing"] == {"done_bytes": 4, "total_bytes": package.size, "unpacking": False}
    # A second press is not a second download, and what is being fetched is not removed.
    await console.post("/console/runtimes/plain/install")
    refused = await console.post("/console/runtimes/plain/uninstall")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "runtime_installing" and len(maker.asked) == 1

    given_up = (await console.post("/console/runtimes/plain/install/cancel")).json()
    # The user's own word is no failure to tell them of.
    assert given_up["installing"] is False and given_up["install_error"] is None and given_up["install_problem"] is None
    assert given_up["install"]["doing"] is None and given_up["install"]["installed"] is None

    maker.instead.clear()
    await console.post("/console/runtimes/plain/install")
    assert (await _until(console, lambda told: not told["installing"]))["install"]["installed"] == "3.1.0"
    # Too late to give up: it is there, and stays.
    assert (await console.post("/console/runtimes/plain/install/cancel")).json()["install"]["installed"] == "3.1.0"
    assert (await console.get("/console/runtimes/nobody/install")).status_code == 404
    assert (await console.post("/console/runtimes/nobody/install/cancel")).status_code == 404


async def test_a_page_that_asks_as_it_gets_there_is_not_told_that_nothing_happens(
    console: httpx.AsyncClient, maker: Maker, monkeypatch: pytest.MonkeyPatch,
) -> None:
    go_on, over, looked = asyncio.Event(), asyncio.Event(), []
    data = maker.files[maker.releases["plain"].platforms[TAG][0].path]

    class Slowly(httpx.AsyncByteStream):
        async def __aiter__(self):
            await go_on.wait()
            yield data

    async def install(self: _Host, name: str, on_progress: Any = None, **_how: Any) -> None:
        await self.driver.install(_idle, on_progress)
        over.set()

    async def state(self: _Host, name: str) -> dict[str, Any]:
        told = self.driver.install_state()
        if not looked:
            looked.append(name)
            # It gets there between this look and the answer.
            go_on.set()
            await over.wait()
            await asyncio.sleep(0.05)
        return told

    maker.instead[f"{table.NPM_HOSTS[0]}/{maker.releases['plain'].platforms[TAG][0].path}"] = Slowly()
    monkeypatch.setattr(_Host, "install_runtime", install)
    monkeypatch.setattr(_Host, "runtime_install_state", state)
    await console.post("/console/runtimes/plain/install")
    told = (await console.get("/console/runtimes/plain/install")).json()
    assert told["install"]["installed"] is None and told["installing"] is True
    told = (await console.get("/console/runtimes/plain/install")).json()
    assert told["install"]["installed"] == "3.1.0" and told["installing"] is False


async def test_a_page_is_told_why_it_came_to_nothing(console: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage(10, 10, 0))
    await console.post("/console/runtimes/plain/install")
    told = await _until(console, lambda told: not told["installing"])
    assert told["install_problem"]["code"] == "runtime_install_disk" and told["install_problem"]["short"] > 0 and told["install_error"]
