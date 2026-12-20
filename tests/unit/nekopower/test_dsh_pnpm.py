"""Fetching the pnpm that adds plugins to dsh (``nekopower.dsh.pnpm``), from registries made up here."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import tarfile
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest

from config import nekopower_settings
from nekopower.dsh import pnpm
from nekopower.dsh.profile import DshPluginError

TAG = "linux-x64"
FIRST, MIRROR = "https://first.test", "https://mirror.test"
PROGRAM = b"not really pnpm\n" * 64


def _tgz(files: dict[str, bytes], *, below: str = "package/") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{below}{name}")
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


MAIN = _tgz({"dist/pnpm.mjs": b"// pnpm itself\n", pnpm.program_name(): b"placeholder\n", "package.json": b"{}"})
PLATFORM = _tgz({pnpm.program_name(): PROGRAM, "package.json": b"{}"})


class Registries:
    """What each registry serves: every file by its address, unless it is named in ``instead``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, main: bytes = MAIN, platform: bytes = PLATFORM) -> None:
        def entry(name: str, data: bytes) -> dict[str, str | int]:
            file = f"{name.rpartition('/')[2]}-1.tgz"
            return {"name": name, "file": file, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}

        self.packages = {"main": entry("@pnpm/exe", main), TAG: entry(f"@pnpm/{TAG}", platform)}
        self.files = {f"/{item['name']}/-/{item['file']}": data for item, data in
                      zip(self.packages.values(), (main, platform), strict=True)}
        self.instead: dict[tuple[str, str], bytes | int | Exception] = {}
        self.asked: list[str] = []
        monkeypatch.setattr(nekopower_settings, "DSH_PNPM_PACKAGES", self.packages)
        monkeypatch.setattr(nekopower_settings, "DSH_PNPM_REGISTRIES", (FIRST, MIRROR))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = f"{request.url.scheme}://{request.url.host}"
        self.asked.append(str(request.url))
        answer: Any = self.instead.get((host, "ping" if request.url.path == "/-/ping" else request.url.path))
        if answer is None:
            answer = b"{}" if request.url.path == "/-/ping" else self.files.get(request.url.path, 404)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer) if isinstance(answer, int) else httpx.Response(200, content=answer)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    @property
    def platform_path(self) -> str:
        return list(self.files)[1]


@pytest.fixture
def registries(monkeypatch: pytest.MonkeyPatch) -> Registries:
    return Registries(monkeypatch)


def _left(root: Path) -> list[str]:
    directory = pnpm.pnpm_root(root)
    return sorted(item.name for item in directory.iterdir()) if directory.exists() else []


async def test_pnpm_is_fetched_once_and_put_together_from_its_two_files(tmp_path: Path, registries: Registries) -> None:
    seen: list[tuple[int, int]] = []
    came_from = await pnpm.fetch(
        tmp_path, TAG, transport=registries.transport, on_progress=lambda fetched, size: seen.append((fetched, size))
    )
    assert came_from == FIRST
    directory = pnpm.program_dir(tmp_path)
    assert (directory / pnpm.program_name()).read_bytes() == PROGRAM
    assert (directory / "dist" / "pnpm.mjs").read_bytes() == b"// pnpm itself\n"
    assert os.name == "nt" or os.access(directory / pnpm.program_name(), os.X_OK)
    # Nothing half made is left; beside pnpm, which registry delivered it.
    assert _left(tmp_path) == sorted([directory.name, pnpm.REGISTRY_FILE]) and pnpm.remembered_registry(tmp_path) == FIRST
    # Told of both files as of one.
    total = len(MAIN) + len(PLATFORM)
    assert seen[-1] == (total, total) and [done for done, _ in seen] == sorted(done for done, _ in seen)
    asked = len(registries.asked)
    assert await pnpm.fetch(tmp_path, TAG, transport=registries.transport) is None
    assert len(registries.asked) == asked


def _same_size_but_other() -> bytes:
    """The platform's file with one byte changed: only its SHA-256 tells it apart."""
    data = bytearray(PLATFORM)
    data[len(data) // 2] ^= 0xFF
    return bytes(data)


@pytest.mark.parametrize("instead", [
    _tgz({pnpm.program_name(): b"something else\n"}), _same_size_but_other(), PLATFORM + b"more", 503,
    httpx.ReadTimeout("slow"),
], ids=["other-size", "same-size", "longer", "unavailable", "timeout"])
async def test_a_file_that_is_not_the_one_recorded_is_never_used(
    tmp_path: Path, registries: Registries, instead: Any
) -> None:
    registries.instead[FIRST, registries.platform_path] = instead
    # The registry that delivered the larger file is the one to fetch plugins from.
    assert await pnpm.fetch(tmp_path, TAG, transport=registries.transport) == MIRROR
    assert (pnpm.program_dir(tmp_path) / pnpm.program_name()).read_bytes() == PROGRAM

    other = tmp_path / "other"
    registries.instead[MIRROR, registries.platform_path] = instead
    with pytest.raises(DshPluginError) as failed:
        await pnpm.fetch(other, TAG, transport=registries.transport)
    assert failed.value.code == "dsh_pnpm_download" and FIRST in str(failed.value) and MIRROR in str(failed.value)
    assert _left(other) == [] and not pnpm.ready(other)


async def test_a_registry_that_does_not_answer_is_passed_over(tmp_path: Path, registries: Registries) -> None:
    registries.instead[FIRST, "ping"] = httpx.ConnectError("no")
    assert await pnpm.fetch(tmp_path, TAG, transport=registries.transport) == MIRROR
    assert not any(url.startswith(FIRST) and not url.endswith("/ping") for url in registries.asked)
    assert await pnpm.registries_for(tmp_path, fetches=True, transport=registries.transport) == [MIRROR]
    registries.instead[MIRROR, "ping"] = 500
    for call in (
        pnpm.fetch(tmp_path / "other", TAG, transport=registries.transport),
        pnpm.registries_for(tmp_path, fetches=True, transport=registries.transport),
    ):
        with pytest.raises(DshPluginError) as failed:
            await call
        assert failed.value.code == "dsh_plugin_network"


async def test_a_command_that_fetches_nothing_names_the_registry_that_last_delivered_without_asking_it(
    tmp_path: Path, registries: Registries
) -> None:
    assert await pnpm.registries_for(tmp_path, fetches=False, transport=registries.transport) == []
    pnpm.remember_registry(tmp_path, MIRROR)
    assert await pnpm.registries_for(tmp_path, fetches=False, transport=registries.transport) == [MIRROR]
    # Something else written there is not taken for a registry.
    pnpm.remember_registry(tmp_path, "https://elsewhere.test")
    assert await pnpm.registries_for(tmp_path, fetches=False, transport=registries.transport) == []
    assert registries.asked == []


async def test_a_system_pnpm_is_not_built_for_is_told_so(tmp_path: Path, registries: Registries) -> None:
    for tag in ("macos-x64", None):
        with pytest.raises(DshPluginError) as failed:
            await pnpm.fetch(tmp_path, tag, transport=registries.transport)
        assert failed.value.code == "dsh_pnpm_platform"
    assert registries.asked == []


async def test_what_is_left_of_an_earlier_try_is_replaced(tmp_path: Path, registries: Registries) -> None:
    directory = pnpm.program_dir(tmp_path)
    # As after a virus scanner took the program away, and after a run that was cut off.
    (directory / "dist").mkdir(parents=True)
    (directory / "dist" / "old.mjs").write_text("// what was left", encoding="utf-8")
    cut_off = directory.with_name(f"{directory.name}.partial-abc")
    cut_off.mkdir()
    await pnpm.fetch(tmp_path, TAG, transport=registries.transport)
    assert pnpm.ready(tmp_path) and not (directory / "dist" / "old.mjs").exists()
    assert _left(tmp_path) == sorted([directory.name, pnpm.REGISTRY_FILE])


async def test_a_package_that_would_be_unpacked_outside_its_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    registries = Registries(monkeypatch, main=_tgz({"evil.txt": b"evil"}, below="package/../../"))
    with pytest.raises(DshPluginError) as failed:
        await pnpm.fetch(root, TAG, transport=registries.transport)
    assert failed.value.code == "dsh_pnpm_download"
    assert list(tmp_path.rglob("evil.txt")) == [] and _left(root) == []


@pytest.mark.parametrize("below", ["../", "/"])
async def test_the_directory_everything_lies_in_is_left_out_whatever_it_is_called(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, below: str
) -> None:
    root = tmp_path / "root"
    registries = Registries(monkeypatch, main=_tgz({"dist/odd.mjs": b"odd"}, below=below))
    await pnpm.fetch(root, TAG, transport=registries.transport)
    assert list(tmp_path.rglob("odd.mjs")) == [pnpm.program_dir(root) / "dist" / "odd.mjs"]


async def test_a_fetch_that_is_cancelled_leaves_nothing(tmp_path: Path, registries: Registries) -> None:
    started = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/-/ping":
            return httpx.Response(200)
        started.set()
        await asyncio.sleep(60)
        raise AssertionError("not cancelled")

    fetching = asyncio.ensure_future(pnpm.fetch(tmp_path, TAG, transport=httpx.MockTransport(slow)))
    await asyncio.wait_for(started.wait(), 10)
    fetching.cancel()
    with pytest.raises(asyncio.CancelledError):
        await fetching
    assert _left(tmp_path) == []
