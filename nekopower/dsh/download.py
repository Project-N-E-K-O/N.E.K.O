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

"""Fetching a file that is checked before it is used: dsh's program, and pnpm."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from nekopower.dsh.profile import DshUnavailable
from utils.asyncio_executor import to_thread_through_cancellation

logger = logging.getLogger(__name__)

CHUNK_BYTES = 1 << 20

# Called with the bytes fetched so far and the size of the file.
Progress = Callable[[int, int], None]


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
    sha256: str,
    what: str,
    transport: Any = None,
    on_progress: Progress | None = None,
) -> str:
    """Fetch a file to ``target`` from the first host that delivers it intact; returns that host.

    ``sources`` are pairs of a host, as it is told of and returned, and the
    address the file has there. The file is accepted only with the size and
    the SHA-256 given; one that differs is deleted, never left for anyone to
    use. Raises ``DshUnavailable`` naming ``what`` when no host delivered it.
    """
    import httpx2 as httpx

    await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
    failures: list[str] = []
    async with httpx.AsyncClient(**client_options(transport)) as client:
        for host, url in sources:
            digest = hashlib.sha256()
            fetched = 0
            try:
                async with client.stream("GET", url) as answer:
                    if answer.status_code != 200:
                        failures.append(f"{host}: HTTP {answer.status_code}")
                        continue
                    handle = await to_thread_through_cancellation(open, target, "wb")
                    try:
                        async for chunk in answer.aiter_bytes(CHUNK_BYTES):
                            fetched += len(chunk)
                            if fetched > size:
                                break
                            digest.update(chunk)
                            await to_thread_through_cancellation(handle.write, chunk)
                            if on_progress is not None:
                                on_progress(fetched, size)
                    finally:
                        await to_thread_through_cancellation(handle.close)
            except httpx.HTTPError as exc:
                failures.append(f"{host}: {type(exc).__name__}")
                continue
            if fetched != size or digest.hexdigest() != sha256:
                # Not the file that was verified: never unpacked, never run.
                failures.append(f"{host}: the file is not the one expected")
                await asyncio.to_thread(remove_path, target)
                continue
            return host
    await asyncio.to_thread(remove_path, target)
    raise DshUnavailable(f"{what} could not be downloaded (" + "; ".join(failures) + ")")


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
