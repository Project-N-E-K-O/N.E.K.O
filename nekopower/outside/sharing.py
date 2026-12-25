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
is put aside under another name, never removed. Blocking, all of it.

These are the user's own conversations, and a program the host knows nothing
of may be writing to any of them at any moment. So whatever changed since it
was looked at is neither removed nor written over, all the way through. That
is not a matter of looking once more: no step here could do it.

* A file of a session is made where there is none of that name (which is
  refused where one came to be meanwhile), or written to at its end. None
  that is there is replaced, removed or cut. (Where a line could not be
  written whole, those bytes of it, which nobody else ever wrote, are made
  empty lines in their place: ``_add``.)
* A folder of sessions is given another name. One goes only where it is
  empty, or where nobody but this module ever knew of it (``part``).
* Of two that do not go on from each other both stay, the account's own in
  the folder that was put aside, and the user is told (``Shared.differing``).

Whoever changes something here keeps it so.
"""

from __future__ import annotations

import contextlib
import errno
import filecmp
import logging
import os
import re
import shutil
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

logger = logging.getLogger(__name__)

# What a folder that was put aside is called from then on.
KEPT = ".before-sharing"
# And all that is left beside those of an account for the user to find: that, and what was in the way as a link was made again.
_STAYS = re.compile(r".+\.(?:before-sharing|parting)(?:-\d+)?")
# How a file is given a name that none has (``_put``): Windows refuses to rename it to one that is taken. Elsewhere that
# would replace what is there, and the name is given as a second one (a hard link), which is refused then.
_BY_RENAMING = os.name == "nt"


class NoLinks(OSError):
    """A link could not be made where one is needed: closing whatever is open there is no help."""


@dataclass(slots=True)
class Shared:
    # Files both had, with something else in each: the account's own stays in what was put aside.
    differing: list[str] = field(default_factory=list)
    # The folders that were put aside.
    kept: list[str] = field(default_factory=list)
    # Those of them of which something could not be read, or copied (``_join_again``): there may be more in them that the others have not.
    partly: list[str] = field(default_factory=list)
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


@contextlib.contextmanager
def _needing_links() -> Iterator[None]:
    """Say of what is made in here that it is a link that could not be made; not where there is something of that name, nor where the disk is full."""
    try:
        yield
    except OSError as exc:
        if isinstance(exc, FileExistsError) or exc.errno == errno.ENOSPC:
            raise
        raise NoLinks(str(exc)) from exc


def _put(part: Path, other: Path) -> None:
    """Give a file another name, in the same folder. Raises ``FileExistsError`` where there is one of that name, whoever made it and when."""
    if _BY_RENAMING:
        os.rename(part, other)
    else:
        with _needing_links():
            os.link(part, other)


def fs_path(path: Path | str) -> str:
    """A path as Windows opens it past 260 characters; as it is elsewhere."""
    text = os.path.abspath(str(path))
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    return "\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text


def _walk(source: Path) -> Iterator[tuple[Path, list[str], list[str]]]:
    """Go through what is below a folder, links left out. Raises ``OSError`` for one that cannot be read: nothing is passed over unsaid."""

    def failed(error: OSError) -> None:
        raise error

    for directory, folders, files in os.walk(source, onerror=failed):
        here = Path(directory)
        folders[:] = [name for name in folders if not is_link(here / name)]
        yield here, folders, files


def _made_there(one: Path, other: Path) -> bool:
    """Copy a file to where there is none: whole, or not there. False where there is one, also one that came to be meanwhile."""
    if other.exists():
        return False
    part = _free(other, ".copying")
    # (Not over one of that name, whoever's: what is taken away below is only what was made here.)
    copied = part.open("xb")
    try:
        with copied, one.open("rb") as source:
            shutil.copyfileobj(source, copied, 1 << 20)
        shutil.copystat(one, part)
        # (Not over one that is there, as ``os.replace`` would.)
        _put(part, other)
    except FileExistsError:
        return False
    finally:
        part.unlink(missing_ok=True)
    return True


def _to_append(path: Path) -> BinaryIO:
    """Open a file to write at its end, wherever that is by then."""
    if os.name != "nt":
        return open(path, "ab", buffering=0)
    import _winapi
    import msvcrt

    # With the right to append and no other the system finds the end with each write. Opened as usual, the end is looked
    # for first and written to after that: over what another program wrote in between.
    appends, shared_with_all = 0x0004, 0x0007
    handle = _winapi.CreateFile(str(path), appends, shared_with_all, 0, _winapi.OPEN_EXISTING, 0, 0)
    return open(msvcrt.open_osfhandle(handle, 0), "wb", buffering=0)


def _goes_on(one: Path, other: Path) -> int | None:
    """Return how much of a file is all that another has, where there is more after it; None where it does not go on from that."""
    much = 0
    with one.open("rb") as longer, other.open("rb") as shorter:
        while piece := shorter.read(1 << 20):
            if longer.read(len(piece)) != piece:
                return None
            much += len(piece)
        return much if longer.read(1) else None


def _add(file: BinaryIO, path: Path, lines: bytes) -> None:
    """Write whole lines to the end of a file that was opened for it. Raises ``OSError`` where they do not go in, the disk being full."""
    wrote = file.write(lines)
    if wrote == len(lines):
        return
    # Half a line would be lost with whatever is written after it. The file is not cut for that: another program may
    # have written to it since. What is there of that line is made empty lines instead, which say nothing to anybody.
    half = lines[lines.rfind(b"\n", 0, wrote) + 1 : wrote]
    try:
        with path.open("r+b") as again:
            at = file.tell() - len(half)
            again.seek(at)
            if again.read(len(half)) == half:
                again.seek(at)
                again.write(b"\n" * len(half))
    except OSError:
        # That the disk is full is what to say all the same.
        logger.warning("half a line may be left at the end of %s", path, exc_info=True)
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(path))


def _brought_on(one: Path, other: Path) -> bool:
    """Write to the end of ``other`` what ``one`` has more; False where that does not go on from it, or did not any more.

    And where that is not all: a line its program is in the middle of (or
    never got to the end of) is not written. What is said there next would
    be on that same line, and neither could be read.
    """
    much = _goes_on(one, other)
    if much is None:
        return False
    if shutil.disk_usage(other.parent).free <= one.stat().st_size - much:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(other))
    with one.open("rb") as longer, _to_append(other) as at_the_end:
        if other.stat().st_size != much:
            # Something else was said there since it was compared.
            return False
        longer.seek(much)
        half, wrote = b"", False
        # Whole lines at a time: what another program writes meanwhile comes between two of them, and not into one.
        while not half and (lines := longer.readlines(1 << 20)):
            # (Other files are whole without an end of the last line.)
            if one.suffix == ".jsonl" and not lines[-1].endswith(b"\n"):
                half = lines.pop()
            if lines:
                _add(at_the_end, other, b"".join(lines))
                wrote = True
        # Further on than that, there is something of another program's between: both are in it, and that is to be told.
        alone = at_the_end.tell() == longer.tell() - len(half)
    if wrote:
        # As old as what it has now, also where half a line is left out: a list goes by that.
        told = one.stat()
        os.utime(other, ns=(told.st_atime_ns, told.st_mtime_ns))
        # Looked at after that, and not before: what is said there from here on gives it its own time.
        if other.stat().st_size != told.st_size - len(half):
            os.utime(other)
    return alone and not half


def _copy_in(
    source: Path, target: Path, *, again: bool = False, unlike: Collection[str] = (),
    differing: list[str] | None = None, passed_over: list[str] | None = None,
) -> list[str]:
    """Have what is below ``source`` below ``target`` too; returns what is something else there, by where it is below them.

    ``again``: this was done already, and most is as it was (a copy has the
    time of what it is a copy of). ``unlike``: what it returned then; of
    those it is not enough that they are of one size and one time.
    ``differing``: what it returns is put in there as it is found, for
    whoever is to know of it also where the rest cannot be gone through.
    ``passed_over``: files that could not be read or copied are put in there,
    and the others are gone on with. Without it the first ends it all.
    """
    differing = differing if differing is not None else []
    # It remembers what it found of two names, for as long as neither has another size or time. A folder may be gone since, and its name another's.
    filecmp.clear_cache()
    for here, _folders, files in _walk(source):
        there = target / here.relative_to(source)
        there.mkdir(parents=True, exist_ok=True)
        for name in files:
            one, other = here / name, there / name
            about = str(one.relative_to(source))
            try:
                if _made_there(one, other) or filecmp.cmp(one, other, shallow=again and about not in unlike):
                    continue
                # (Where the other one goes on from this, it has all of it.)
                if not _brought_on(one, other) and _goes_on(other, one) is None:
                    differing.append(about)
            except OSError:
                if passed_over is None:
                    raise
                logger.warning("a file of a session could not be put with those of the others: %s", one, exc_info=True)
                passed_over.append(about)
    return differing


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
    """See that a link can be made where ``link`` is to be, before anything is moved. Raises ``NoLinks`` where none can (exFAT, say).

    And that files can be put there (``_put``), as they are when an account
    has its own again (``part``): what could be linked, and then not be
    parted, is not linked. (Whether they can be put where ``target`` is, the
    first that is copied there tells, which is before anything is moved too.)
    """
    trial = _free(link, ".trial")
    try:
        with _needing_links():
            _link(target, trial)
    finally:
        _clear(trial)
    if _BY_RENAMING:
        return
    part = _free(link, ".trial")
    part.open("xb").close()
    try:
        other = _free(link, ".trial")
        _put(part, other)
        other.unlink()
    finally:
        part.unlink(missing_ok=True)


def share(own: Path, home: Path, folders: Sequence[str]) -> Shared:
    """Have the account whose directory is ``home`` use the session folders of ``own``. Raises ``OSError``, mostly.

    One that is linked already is left as it is. Where one fails, all of them
    are as they were.
    """
    result = Shared()
    try:
        _share(own, home, folders, result)
    except BaseException:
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
        unlike: list[str] = []
        if link.exists():
            # (What is not the same yet is looked at once more: a line may be in the middle of being written.)
            unlike = _copy_in(link, target)
            aside = _free(link)
            # At once, or not at all: while a program has something in it open, Windows refuses.
            os.rename(link, aside)
        try:
            # Right away: a program that finds no folder there makes one.
            _link(target, link)
        except OSError:
            _clear(link)
            _put_back(link, aside, elsewhere)
            raise
        # Noted at once: whatever goes wrong from here on, this one is taken back too.
        result.made.append((link, aside, elsewhere))
        if aside is not None:
            # What was written to it while it was copied, and by whoever had something in it open.
            result.differing.extend(_copy_in(aside, target, again=True, unlike=unlike))
            with contextlib.suppress(OSError):
                # Goes only where there is nothing in it.
                os.rmdir(aside)
                result.made[-1] = (link, None, elsewhere)
                continue
            result.kept.append(str(aside))
        else:
            # The host may have gone away after a folder was put aside, and before there was a link in its place.
            for left in sorted(link.parent.glob(f"{name}{KEPT}*")):
                if left.is_dir() and not is_link(left):
                    result.differing.extend(_copy_in(left, target))


def _copy_those(source: Path, target: Path, sessions: Collection[str]) -> None:
    """Copy what is named after one of these sessions, files and folders, to the same place below ``target``."""

    def is_theirs(name: str) -> bool:
        return any(session in name for session in sessions)

    for here, folders, files in _walk(source):
        there = target / here.relative_to(source)
        for name in [name for name in folders if is_theirs(name)]:
            folders.remove(name)
            _copy_in(here / name, there / name)
        for name in files:
            if is_theirs(name):
                there.mkdir(parents=True, exist_ok=True)
                _made_there(here / name, there / name)


def part(
    own: Path, home: Path, folders: Sequence[str], sessions: Collection[str] = (), left: Shared | None = None,
) -> list[tuple[Path, Path]]:
    """Take the links of an account to the folders of ``own`` away again; returns each with where it led (``join_again``).

    One that leads to some other place is the user's, and stays
    (``is_elsewhere``). Raises ``OSError``: all of them are as they were
    then, and ``left`` has what that left behind (``join_again``).

    It has a copy of ``sessions`` from then on (their ids: those that are
    gone on with as this account) and nothing else; what was shared stays
    where it is.
    """
    parted: list[tuple[Path, Path]] = []
    left = left if left is not None else Shared()
    try:
        for name in folders:
            link = home / name
            if not is_link(link) or not _leads_to(link, own / name):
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
            except BaseException:
                if is_link(link):
                    # Copies, in a folder nobody was ever told of. (Where there is no link, they are all the account
                    # has for now.)
                    shutil.rmtree(fresh, ignore_errors=True)
                elif fresh.exists():
                    left.kept.append(str(fresh))
                raise
            parted.append((link, target))
    except BaseException:
        join_again(parted, left)
        raise
    return parted


def join_again(parted: Sequence[tuple[Path, Path]], left: Shared) -> None:
    """Link the folders again that ``part`` took the links of. ``left`` is told of those that were there meanwhile, and of what differs in them."""
    for link, target in reversed(parted):
        _join_again(link, target, left)


def _join_again(link: Path, target: Path, left: Shared) -> None:
    """Make a folder the link it just was; ``left`` is told what that folder is called now.

    What is in it was copied from there. But it was the account's own since,
    and a program may have written to it, or have it open still: what is in
    it by now goes to the others', and it stays where it is.
    """
    aside, whole = _free(link, ".parting"), False
    try:
        os.rename(link, aside)
        try:
            _link(target, link)
        except OSError:
            _clear(link)
            os.rename(aside, link)
            raise
        # (Not ``again``: nobody looks at them after this, and what is said here of what differs is all the user hears of it.)
        passed_over: list[str] = []
        _copy_in(aside, target, differing=left.differing, passed_over=passed_over)
        whole = not passed_over
    except OSError:
        logger.warning("a folder of sessions could not be linked again: %s", link, exc_info=True)
    if aside.exists():
        left.kept.append(str(aside))
        if not whole:
            left.partly.append(str(aside))


def carry_off(home: Path, place: Path) -> tuple[list[Path], list[Path]]:
    """Move what was put aside for an account out of its directory, which is about to be removed; returns where it is now, and what could not be moved.

    There may be sessions in it that went nowhere else: the directory is to
    stay for as long as any of it is left there. Raises ``OSError`` where it
    cannot be looked for.
    """
    found: list[Path] = []
    # (A program may have put something in it far down: Codex keeps a repository of plugins there.)
    for here, folders, _files in _walk(Path(fs_path(home))):
        aside = [name for name in folders if _STAYS.fullmatch(name)]
        # (What is below one goes with it.)
        folders[:] = [name for name in folders if name not in aside]
        found.extend(here / name for name in aside)
    moved: list[Path] = []
    left: list[Path] = []
    for folder in found:
        try:
            place.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.rename(folder, target := _free(place / folder.name, ""))
        except OSError:
            logger.warning("what was put aside of an account's sessions could not be moved yet: %s", folder, exc_info=True)
            left.append(folder)
        else:
            moved.append(target)
    return moved, left


def _leads_to(link: Path, target: Path) -> bool:
    return os.path.realpath(link) == os.path.realpath(target)


def shares(own: Path, home: Path, folders: Sequence[str]) -> bool:
    """Whether every session folder of an account is a link to that of ``own``."""
    return bool(folders) and all(is_link(home / name) and _leads_to(home / name, own / name) for name in folders)


def is_linked(own: Path, home: Path, folders: Sequence[str]) -> bool:
    """Whether any session folder of an account is a link to that of ``own``: there is something to ``part``."""
    return any(is_link(home / name) and _leads_to(home / name, own / name) for name in folders)


def is_elsewhere(own: Path, home: Path, folders: Sequence[str]) -> bool:
    """Whether a session folder of an account is a link to some other place than ``own``.

    The user linked it there; or it was linked here, and ``own`` is another
    since (the user's sign-in moved). Nothing about it tells which.
    """
    return any(is_link(home / name) and not _leads_to(home / name, own / name) for name in folders)
