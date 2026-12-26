# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Fetching a program the user asked for: each file is checked before it is used, and only unpacked, never run.

Used for dsh and its pnpm (``nekopower/dsh``) and for the agents of other
makers (``nekopower/acp/install.py``). What is fetched, how large it is and
what it has to hash to are written down in this repository; nothing here
asks a registry what there is.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import platform
import shutil
import stat
import sys
import tarfile
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from utils.asyncio_executor import to_thread_through_cancellation

logger = logging.getLogger(__name__)

CHUNK_BYTES = 1 << 20

# Called with the bytes fetched so far and the size of the file.
Progress = Callable[[int, int], None]

_SYSTEMS = {"win32": "win", "darwin": "macos", "linux": "linux"}
_MACHINES = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}


class DownloadFailed(RuntimeError):
    """No host delivered a file; the text names each and why.

    ``code``: ``mismatch`` where one sent something else than the file that
    was verified, ``network`` where none sent anything of that size.
    """

    def __init__(self, reason: str, *, code: Literal["network", "mismatch"]) -> None:
        super().__init__(reason)
        self.code = code


# -- which computer this is -------------------------------------------------


def _numbers(version: str) -> tuple[int, ...]:
    """Return the leading numbers of a version; nothing for one that does not start with a number."""
    numbers = []
    for part in version.split("."):
        if not part.isdigit():
            break
        numbers.append(int(part))
    return tuple(numbers)


def machine_tag(*, min_macos: int, min_glibc: tuple[int, int], only_glibc: bool = False) -> str | None:
    """Return this computer as ``<win|macos|linux>-<x64|arm64>``, or None for another, or one too old. Blocking.

    Only what is known to be older counts: a system that does not tell its
    version is taken to be new enough. ``only_glibc``: a Linux with another C
    library is none either.
    """
    system, machine = _SYSTEMS.get(sys.platform), _MACHINES.get(platform.machine().lower())
    if system is None or machine is None:
        return None
    if system == "macos":
        version = _numbers(platform.mac_ver()[0])
        if version and version[0] < min_macos:
            return None
    if system == "linux":
        library, said = platform.libc_ver()
        version = _numbers(said)
        if only_glibc and library != "glibc":
            return None
        if library == "glibc" and len(version) >= 2 and version[:2] < tuple(min_glibc):
            return None
    return f"{system}-{machine}"


# -- fetching ----------------------------------------------------------------


def client_options(transport: Any = None) -> dict[str, Any]:
    """Return what an ``httpx`` client that fetches is made with; ``transport`` is for tests."""
    import httpx2 as httpx

    from config.nekopower_settings import DSH_DOWNLOAD_CONNECT_SECONDS, DSH_DOWNLOAD_READ_SECONDS

    timeout = httpx.Timeout(
        connect=DSH_DOWNLOAD_CONNECT_SECONDS,
        read=DSH_DOWNLOAD_READ_SECONDS,
        write=DSH_DOWNLOAD_CONNECT_SECONDS,
        pool=DSH_DOWNLOAD_CONNECT_SECONDS,
    )
    options: dict[str, Any] = {"timeout": timeout, "follow_redirects": True}
    if transport is not None:
        options["transport"] = transport
    return options


async def fetch_checked(
    sources: Sequence[tuple[str, str]],
    target: Path,
    *,
    size: int,
    digest: str,
    algorithm: Literal["sha256", "sha512"] = "sha256",
    what: str,
    transport: Any = None,
    on_progress: Progress | None = None,
) -> str:
    """Fetch a file to ``target`` from the first host that delivers it intact; returns that host.

    ``sources`` are pairs of a host, as it is told of and returned, and the
    address the file has there. The file is accepted only with the size and
    the digest given (in hexadecimal); one that differs is deleted, never left
    for anyone to use. Raises ``DownloadFailed`` naming ``what`` when no host
    delivered it. Cancelled, it leaves what it had: whoever cancels removes it.
    """
    import httpx2 as httpx

    await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
    failures: list[str] = []
    another = False
    async with httpx.AsyncClient(**client_options(transport)) as client:
        for host, url in sources:
            seen = hashlib.new(algorithm)
            fetched = 0
            try:
                async with client.stream("GET", url) as answer:
                    if answer.status_code != 200:
                        failures.append(f"{host}: HTTP {answer.status_code}")
                        continue
                    opened: list[Any] = []
                    try:
                        # Kept where it is closed from: given up while it is being opened, nothing is returned.
                        await to_thread_through_cancellation(lambda: opened.append(open(target, "wb")))
                        async for chunk in answer.aiter_bytes(CHUNK_BYTES):
                            fetched += len(chunk)
                            if fetched > size:
                                break
                            seen.update(chunk)
                            await to_thread_through_cancellation(opened[0].write, chunk)
                            if on_progress is not None:
                                on_progress(fetched, size)
                    finally:
                        for handle in opened:
                            await to_thread_through_cancellation(handle.close)
            except httpx.HTTPError as exc:
                failures.append(f"{host}: {type(exc).__name__}")
                continue
            if fetched != size or seen.hexdigest() != digest:
                # Not the file that was verified: never unpacked, never run.
                failures.append(f"{host}: the file is not the one expected")
                another = True
                await asyncio.to_thread(remove_path, target)
                continue
            return host
    await asyncio.to_thread(remove_path, target)
    raise DownloadFailed(
        f"{what} could not be downloaded (" + "; ".join(failures) + ")", code="mismatch" if another else "network",
    )


# -- files -------------------------------------------------------------------


def remove_path(path: Path, *, strict: bool = False) -> None:
    """Blocking: delete a file or a directory tree; missing is fine."""
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    except FileNotFoundError:
        # Gone already: that is what was asked for.
        pass
    except OSError:
        if strict:
            raise
        logger.warning("could not remove %s", path.name, exc_info=True)


def unpack_npm(archive: Path, target: Path) -> None:
    """Blocking: unpack the files of an npm package, without the directory everything in it lies in.

    Nothing of it is run, the scripts it names for its installation neither.
    Raises ``tarfile.TarError`` for one that names a path outside of itself.
    """
    target.mkdir(parents=True)
    root = os.path.realpath(target)
    with tarfile.open(archive, "r:gz") as bundle:
        for member in bundle:
            inner = PurePosixPath(member.name).parts[1:]
            if not member.isfile() or not inner:
                continue
            # Not ``extract`` with its ``filter``, which Python has since 3.11.4 only.
            path = os.path.realpath(os.path.join(root, *inner))
            if os.path.commonpath([root, path]) != root:
                raise tarfile.TarError(f"{member.name!r} leads outside the package")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            source = bundle.extractfile(member)
            assert source is not None  # it is a file
            with source, open(path, "wb") as sink:
                shutil.copyfileobj(source, sink, CHUNK_BYTES)
            if member.mode & stat.S_IXUSR and os.name != "nt":
                os.chmod(path, 0o755)
