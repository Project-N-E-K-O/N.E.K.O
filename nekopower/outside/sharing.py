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

"""Several accounts of a kind with one set of sessions: their folders are linked to those of the user's own sign-in.

Design document ``08``, section 9. For a kind whose sessions are in folders
of their own (``Way.shared_folders``), below the directory each account has.
What an account had already is copied to the others' first, and its folder
is put aside under another name, never removed: nothing that was written is
lost, whatever stops this half way. Blocking, all of it.
"""

from __future__ import annotations

import contextlib
import filecmp
import logging
import os
import shutil
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

# What a folder that was put aside is called from then on.
KEPT = ".before-sharing"
# How often a file is looked at anew that was written to as it was about to be copied over.
_LOOKS = 5


@dataclass(slots=True)
class Shared:
    # Files both had, with something else in each: the account's own stays in what was put aside.
    differing: list[str] = field(default_factory=list)
    # The folders that were put aside.
    kept: list[str] = field(default_factory=list)
    # The links that were made, each with the folder that was put aside for it, or where a link that was there led.
    made: list[tuple[Path, Path | None, Path | None]] = field(default_factory=list)


def is_link(path: Path) -> bool:
    """Whether a path is a link to a folder: a symbolic link, or a junction."""
    if path.is_symlink():
        return True
    try:
        # A junction is no symbolic link to Python before 3.12.
        return os.name == "nt" and bool(os.lstat(path).st_file_attributes & 0x400)
    except (OSError, AttributeError):
        return False


def _link(target: Path, link: Path) -> None:
    if os.name == "nt":
        import _winapi

        # A junction: a symbolic link takes a right most users do not have.
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def _unlink(link: Path) -> None:
    # Of a junction ``rmdir`` takes the link away and nothing of what it leads to.
    os.rmdir(link) if os.name == "nt" and not link.is_symlink() else os.unlink(link)


def _walk(source: Path) -> Iterator[tuple[Path, list[str], list[str]]]:
    """Go through what is below a folder, links left out. Raises ``OSError`` for one that cannot be read: nothing is passed over unsaid."""

    def failed(error: OSError) -> None:
        raise error

    for directory, folders, files in os.walk(source, onerror=failed):
        here = Path(directory)
        folders[:] = [name for name in folders if not is_link(here / name)]
        yield here, folders, files


def _seen(path: Path) -> tuple[int, int] | None:
    """How a file looks, to tell whether it was written to; None where there is none."""
    try:
        told = path.stat()
    except FileNotFoundError:
        return None
    return told.st_size, told.st_mtime_ns


def _copy(one: Path, other: Path, looked: tuple[int, int] | None = None) -> tuple[int, int] | None:
    """Copy a file: whole, or not there. It has another name until it is. Returns how the copy looks, before anybody can write to it.

    ``looked``: how ``other`` was as it was decided to copy over it. A long
    one takes a while: written to in the meantime, it is left as it is, and
    None is returned.
    """
    part = other.with_name(f"{other.name}.copying")
    shutil.copy2(one, part)
    made = _seen(part)
    if _seen(other) != looked:
        part.unlink()
        return None
    os.replace(part, other)
    return made


def _goes_on(one: Path, other: Path) -> bool:
    """Whether a file has all that another has, and more after it."""
    if one.stat().st_size <= other.stat().st_size:
        return False
    with one.open("rb") as longer, other.open("rb") as shorter:
        while piece := shorter.read(1 << 20):
            if longer.read(len(piece)) != piece:
                return False
    return True


def _copy_in(source: Path, target: Path, result: Shared, copied: dict[str, tuple[int, int]], *, again: bool = False) -> None:
    """Copy what is below ``source`` and not below ``target`` there, and note it in ``copied``, with how the copy looks.

    ``again``: what was copied already is, once more, where it was written to
    since. Nothing is lost of what was written to the copy meanwhile: a
    program the host knows nothing of may be at work in either of the two.
    """
    for here, _folders, files in _walk(source):
        there = target / here.relative_to(source)
        there.mkdir(parents=True, exist_ok=True)
        for name in files:
            one, other = here / name, there / name
            about = str(one.relative_to(source))
            for _ in range(_LOOKS):
                looked = _seen(other)
                if looked is not None:
                    # (A copy has the time of what it is a copy of.)
                    if filecmp.cmp(one, other, shallow=again):
                        break
                    # One that only goes on from what is there is the later of the two: it was copied before, and gone
                    # on with since. So is any where what is there is the copy itself, as it was made.
                    if copied.get(about) != looked and not _goes_on(one, other):
                        if about not in result.differing and not _goes_on(other, one):
                            result.differing.append(about)
                        break
                if (made := _copy(one, other, looked)) is not None:
                    copied[about] = made
                    break
            else:
                # Written to each time: it stays, and so does the account's own in what is put aside.
                if about not in result.differing:
                    result.differing.append(about)


def _free(path: Path, ending: str = KEPT) -> Path:
    """A name beside ``path``, with ``ending``, which nothing has."""
    found, number = path.with_name(path.name + ending), 1
    while found.exists() or is_link(found):
        number += 1
        found = path.with_name(f"{path.name}{ending}-{number}")
    return found


def _clear(link: Path) -> None:
    """Take away what a link that could not be made left: Windows makes the folder first, and turns it into one then."""
    with contextlib.suppress(OSError):
        if is_link(link):
            _unlink(link)
        elif link.exists():
            # Only an empty one goes.
            os.rmdir(link)


def _try_link(target: Path, link: Path) -> None:
    """See that a link can be made where ``link`` is to be, before anything is moved. Raises ``OSError`` where none can (exFAT, say)."""
    trial = _free(link, ".trial")
    try:
        _link(target, trial)
    finally:
        _clear(trial)


def share(own: Path, home: Path, folders: Sequence[str]) -> Shared:
    """Have the account whose directory is ``home`` use the session folders of ``own``. Raises ``OSError``.

    One that is linked already is left as it is. Where one fails, all of them
    are as they were.
    """
    result = Shared()
    try:
        _share(own, home, folders, result)
    except OSError:
        undo(result)
        raise
    return result


def undo(done: Shared) -> None:
    """Take back the links that were made, and put back what was there. What was copied to the others' stays there: it is theirs as well."""
    for link, aside, elsewhere in reversed(done.made):
        try:
            _unlink(link)
            _put_back(link, aside, elsewhere)
        except OSError:
            logger.warning("a folder of sessions could not be put back; what was in it is in %s", aside, exc_info=True)
    done.made.clear()


def _put_back(link: Path, aside: Path | None, elsewhere: Path | None) -> None:
    if aside is not None:
        os.rename(aside, link)
    elif elsewhere is not None:
        _link(elsewhere, link)
    else:
        link.mkdir(exist_ok=True)


def _share(own: Path, home: Path, folders: Sequence[str], result: Shared) -> None:
    for name in folders:
        target, link = own / name, home / name
        if link.exists() and os.path.realpath(link) == os.path.realpath(target):
            # Linked already, this one to that or that one to this.
            continue
        target.mkdir(parents=True, exist_ok=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        _try_link(target, link)
        elsewhere = Path(os.path.realpath(link)) if is_link(link) else None
        if elsewhere is not None:
            _unlink(link)
        aside: Path | None = None
        copied: dict[str, tuple[int, int]] = {}
        if link.exists():
            _copy_in(link, target, result, copied)
            aside = _free(link)
            # At once, or not at all: while a program has something in it open, Windows refuses.
            os.rename(link, aside)
        else:
            # The host may have gone away after a folder was put aside, and before there was a link in its place.
            for left in sorted(link.parent.glob(f"{name}{KEPT}*")):
                if left.is_dir() and not is_link(left):
                    _copy_in(left, target, result, copied, again=True)
        try:
            if aside is not None:
                # What was written to it while it was copied.
                _copy_in(aside, target, result, copied, again=True)
            _link(target, link)
        except OSError:
            _clear(link)
            _put_back(link, aside, elsewhere)
            raise
        # Noted at once: whatever goes wrong from here on, this one is taken back too.
        result.made.append((link, aside, elsewhere))
        if aside is not None:
            with contextlib.suppress(OSError):
                # Goes only where there is nothing in it.
                os.rmdir(aside)
                result.made[-1] = (link, None, elsewhere)
                continue
            result.kept.append(str(aside))


def _copy_those(source: Path, target: Path, sessions: Collection[str]) -> None:
    """Copy what is named after one of these sessions, files and folders, to the same place below ``target``."""

    def is_theirs(name: str) -> bool:
        return any(session in name for session in sessions)

    for here, folders, files in _walk(source):
        there = target / here.relative_to(source)
        for name in [name for name in folders if is_theirs(name)]:
            folders.remove(name)
            shutil.copytree(here / name, there / name, dirs_exist_ok=True)
        for name in files:
            if is_theirs(name):
                there.mkdir(parents=True, exist_ok=True)
                _copy(here / name, there / name)


def part(home: Path, folders: Sequence[str], sessions: Collection[str] = ()) -> list[tuple[Path, Path]]:
    """Take the links of an account away again; returns each with where it led (``join_again``).

    Raises ``OSError``: all of them are as they were then.

    It has a copy of ``sessions`` from then on (their ids: those that are
    gone on with as this account) and nothing else; what was shared stays
    where it is.
    """
    parted: list[tuple[Path, Path]] = []
    try:
        for name in folders:
            link = home / name
            if not is_link(link):
                continue
            target, fresh = Path(os.path.realpath(link)), _free(link, ".parting")
            fresh.mkdir()
            try:
                if sessions and link.exists():
                    _copy_those(link, fresh, sessions)
                _unlink(link)
                try:
                    os.rename(fresh, link)
                except OSError:
                    _link(target, link)
                    raise
            except OSError:
                if is_link(link):
                    # (Where it is not, what was copied is all the account has for now.)
                    shutil.rmtree(fresh, ignore_errors=True)
                raise
            parted.append((link, target))
    except OSError:
        join_again(parted)
        raise
    return parted


def join_again(parted: Sequence[tuple[Path, Path]]) -> None:
    """Link the folders again that ``part`` took the links of."""
    for link, target in reversed(parted):
        _join_again(link, target)


def _join_again(link: Path, target: Path) -> None:
    """Make a folder the link it just was.

    What is in it was copied from there. But it was the account's own since,
    and a program the host knows nothing of may have written to it: that
    goes to the others', and the folder stays where it is then.
    """
    try:
        aside = _free(link, ".parting")
        os.rename(link, aside)
        try:
            _link(target, link)
        except OSError:
            _clear(link)
            os.rename(aside, link)
            raise
        written: Shared = Shared()
        copied: dict[str, tuple[int, int]] = {}
        _copy_in(aside, target, written, copied, again=True)
        if copied or written.differing:
            logger.warning("a folder of sessions was written to as it was parted; what was in it is in %s", aside)
        else:
            shutil.rmtree(aside, ignore_errors=True)
    except OSError:
        logger.warning("a folder of sessions could not be linked again: %s", link, exc_info=True)


def shares(home: Path, folders: Sequence[str]) -> bool:
    """Whether every session folder of an account is linked."""
    return bool(folders) and all(is_link(home / name) for name in folders)
