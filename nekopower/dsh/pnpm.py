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

"""The pnpm that adds plugins to dsh: fetched the first time it is needed, and kept below the dsh root.

``dsh plugin`` hands its arguments to a ``pnpm`` it looks for on the PATH,
and most computers have none (nor the Node.js the usual pnpm needs). So the
host fetches the build that needs no Node.js (``DSH_PNPM_PACKAGES``) from the
first registry of ``DSH_PNPM_REGISTRIES`` that answers, each file checked
against its size and SHA-256, and unpacks it to ``<dsh root>/pnpm/<version>/``.
pnpm's store, cache and state lie beside it: nothing is put in the user's own
directories, and an uninstall of dsh removes all of it.

Used by one operation at a time (``plugins.DshPlugins``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import stat
import tarfile
import tempfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from nekopower.dsh.download import Progress, client_options, fetch_checked, remove_path
from nekopower.dsh.profile import DshPluginError, DshUnavailable
from utils.asyncio_executor import to_thread_through_cancellation

logger = logging.getLogger(__name__)

PNPM_DIR = "pnpm"
# Below ``PNPM_DIR``: the registry that last delivered (pnpm, or a plugin).
REGISTRY_FILE = "registry.txt"
_PING_SECONDS = 15.0
_PARTIAL = ".partial-"


def pnpm_root(root: Path) -> Path:
    return root / PNPM_DIR


def program_name() -> str:
    return "pnpm.exe" if os.name == "nt" else "pnpm"


def program_dir(root: Path) -> Path:
    """Return the directory of the pnpm in use, which goes in front of the PATH."""
    from config.nekopower_settings import DSH_PNPM_VERSION

    return pnpm_root(root) / DSH_PNPM_VERSION


def ready(root: Path) -> bool:
    """Blocking: whether pnpm is there."""
    return (program_dir(root) / program_name()).is_file()


def files_for(tag: str | None) -> list[Mapping[str, str | int]] | None:
    """Return what pnpm is made of on a platform, or None when pnpm is not built for it."""
    from config.nekopower_settings import DSH_PNPM_PACKAGES

    platform = DSH_PNPM_PACKAGES.get(tag) if tag is not None else None
    return [DSH_PNPM_PACKAGES["main"], platform] if platform is not None else None


def environment(root: Path, registry: str | None, *, fetches: bool) -> dict[str, str]:
    """Return what pnpm is told by the environment.

    Never by an option on its command line: which options it takes differs
    from command to command, and one it does not know ends the command.
    """
    base = pnpm_root(root)
    told = {
        "pnpm_config_store_dir": str(base / "store"),
        "pnpm_config_cache_dir": str(base / "cache"),
        "pnpm_config_state_dir": str(base / "state"),
        "pnpm_config_update_notifier": "false",
    }
    if registry:
        told["pnpm_config_registry"] = f"{registry}/"
    if not fetches:
        # Before it takes a package out, pnpm asks the registry how old the
        # others are, and without an answer refuses. They were looked at when
        # they were added, and removing one has to work offline.
        told["pnpm_config_minimum_release_age"] = "0"
    return told


def remembered_registry(root: Path) -> str | None:
    """Blocking: return the registry that last delivered, or None."""
    from config.nekopower_settings import DSH_PNPM_REGISTRIES

    try:
        kept = (pnpm_root(root) / REGISTRY_FILE).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    return kept if kept in DSH_PNPM_REGISTRIES else None


def remember_registry(root: Path, registry: str) -> None:
    """Blocking: note which registry delivered."""
    from utils.file_utils import atomic_write_text

    with contextlib.suppress(OSError):
        pnpm_root(root).mkdir(parents=True, exist_ok=True)
        atomic_write_text(pnpm_root(root) / REGISTRY_FILE, registry)


async def answering_registry(transport: Any = None) -> str | None:
    """Return the first registry that answers, or None."""
    import httpx2 as httpx

    from config.nekopower_settings import DSH_PNPM_REGISTRIES

    async with httpx.AsyncClient(**{**client_options(transport), "timeout": _PING_SECONDS}) as client:
        for registry in DSH_PNPM_REGISTRIES:
            try:
                if (await client.get(f"{registry}/-/ping")).is_success:
                    return registry
            except httpx.HTTPError as exc:
                logger.info("package registry %s does not answer (%s)", registry, type(exc).__name__)
    return None


async def registries_for(
    root: Path, *, fetches: bool, first: str | None = None, transport: Any = None
) -> list[str]:
    """Return the registries a command is tried with, in order.

    For one that fetches, ``first`` (one that just delivered) or else the
    first that answers, and those after it: one that answers can still fail
    to deliver. For one that does not, the one
    that last delivered, without asking it: pnpm keeps the registry its
    packages came from and holds a later command that names another to it.
    """
    from config.nekopower_settings import DSH_PNPM_REGISTRIES

    if not fetches:
        kept = await asyncio.to_thread(remembered_registry, root)
        return [kept] if kept is not None else []
    first = first or await answering_registry(transport)
    if first is None:
        raise DshPluginError("dsh_plugin_network", "no package registry answered")
    return list(DSH_PNPM_REGISTRIES[DSH_PNPM_REGISTRIES.index(first) :])


async def fetch(
    root: Path, tag: str | None, *, transport: Any = None, on_progress: Progress | None = None
) -> str | None:
    """Fetch pnpm if it is not there, and return the registry it came from; None when it was there.

    Raises ``DshPluginError`` when it cannot be had.
    """
    from config.nekopower_settings import DSH_PNPM_REGISTRIES

    files = files_for(tag)
    if files is None:
        raise DshPluginError("dsh_pnpm_platform", "pnpm is not built for this computer, so plugins cannot be added to dsh")
    if await asyncio.to_thread(ready, root):
        return None
    total = sum(int(item["size"]) for item in files)
    staging = await to_thread_through_cancellation(_begin, root)
    try:
        first = await answering_registry(transport)
        if first is None:
            raise DshPluginError("dsh_plugin_network", "no package registry answered, so pnpm could not be fetched")
        before = 0
        for item, directory in zip(files, ("program", "platform"), strict=True):
            archive = staging / f"{directory}.tgz"

            def progress(fetched: int, _size: int, done: int = before) -> None:
                if on_progress is not None:
                    on_progress(done + fetched, total)

            first = await fetch_checked(
                # The one that delivered the file before this one, then all of them.
                [(host, f"{host}/{item['name']}/-/{item['file']}") for host in dict.fromkeys((first, *DSH_PNPM_REGISTRIES))],
                archive,
                size=int(item["size"]),
                sha256=str(item["sha256"]),
                what="pnpm",
                transport=transport,
                on_progress=progress,
            )
            before += int(item["size"])
            await to_thread_through_cancellation(_unpack, archive, staging / directory)
        await to_thread_through_cancellation(_put_in_place, staging, program_dir(root))
        # The larger file came from it: it is the one that delivers here.
        await asyncio.to_thread(remember_registry, root, first)
        return first
    except DshUnavailable as exc:
        raise DshPluginError("dsh_pnpm_download", str(exc)) from exc
    except (OSError, tarfile.TarError) as exc:
        raise DshPluginError("dsh_pnpm_download", f"pnpm could not be put in place: {exc}") from exc
    finally:
        await to_thread_through_cancellation(remove_path, staging)


def _begin(root: Path) -> Path:
    """Blocking: return a new directory to fetch into; what a run that was cut off left is removed."""
    directory = program_dir(root)
    directory.parent.mkdir(parents=True, exist_ok=True)
    for left in directory.parent.glob(f"{directory.name}{_PARTIAL}*"):
        remove_path(left)
    return Path(tempfile.mkdtemp(prefix=f"{directory.name}{_PARTIAL}", dir=directory.parent))


def _unpack(archive: Path, target: Path) -> None:
    """Blocking: unpack the files of an npm package, without the directory everything in it lies in."""
    target.mkdir()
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
                shutil.copyfileobj(source, sink)
            if member.mode & stat.S_IXUSR and os.name != "nt":
                os.chmod(path, 0o755)


def _put_in_place(staging: Path, directory: Path) -> None:
    """Blocking: join pnpm's program text and its executable and move them to where pnpm is kept."""
    from utils.file_utils import replace_with_busy_retry

    name = program_name()
    program = staging / "program"
    shutil.copyfile(staging / "platform" / name, program / name)
    if os.name != "nt":
        target = program / name
        target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if directory.exists():
        # Left without its program (taken away by a virus scanner, say): out
        # of the way in one step, and gone with the staging directory.
        replace_with_busy_retry(directory, staging / "broken")
    replace_with_busy_retry(program, directory)
