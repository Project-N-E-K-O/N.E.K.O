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

"""Several accounts of a kind with one set of sessions (``nekopower.outside.sharing``): nothing that was there is lost."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from nekopower.outside.sharing import is_link, part, share, shares


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_what_an_account_had_is_copied_and_put_aside_and_what_differs_is_told(tmp_path):
    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "a" / "same.jsonl", "1")
    write(own / "projects" / "a" / "both.jsonl", "theirs")
    write(home / "projects" / "a" / "same.jsonl", "1")
    write(home / "projects" / "a" / "both.jsonl", "mine")
    write(home / "projects" / "b" / "new.jsonl", "2")
    done = share(own, home, ("projects", "todos"))
    assert is_link(home / "projects") and shares(own, home, ("projects", "todos"))
    assert (own / "projects" / "b" / "new.jsonl").read_text(encoding="utf-8") == "2"
    assert (own / "projects" / "a" / "both.jsonl").read_text(encoding="utf-8") == "theirs"
    assert [Path(name).name for name in done.differing] == ["both.jsonl"]
    kept = home / "projects.before-sharing"
    assert done.kept == [str(kept)] and (kept / "a" / "both.jsonl").read_text(encoding="utf-8") == "mine"
    # Done again, nothing more happens; a session written by either is there for both.
    assert share(own, home, ("projects", "todos")).kept == []
    write(home / "projects" / "b" / "later.jsonl", "3")
    assert (own / "projects" / "b" / "later.jsonl").exists()


def test_parted_again_the_account_begins_empty_and_what_was_shared_stays(tmp_path):
    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "one.jsonl", "1")
    home.mkdir()
    share(own, home, ("projects",))
    assert (home / "projects" / "one.jsonl").exists()
    part(own, home, ("projects",))
    assert not is_link(home / "projects") and list((home / "projects").iterdir()) == []
    assert (own / "projects" / "one.jsonl").read_text(encoding="utf-8") == "1"


def test_removing_an_account_takes_its_links_and_nothing_of_what_they_lead_to(tmp_path):
    from nekopower.acp import account_book

    own, home = tmp_path / "own", tmp_path / "accounts" / f"acc{account_book._GONE}"
    write(own / "projects" / "a" / "one.jsonl", "1")
    write(home / "settings.json", "{}")
    share(own, home, ("projects",))
    assert (home / "projects" / "a" / "one.jsonl").exists()
    account_book._remove_set_aside(tmp_path / "accounts")
    assert not home.exists()
    assert (own / "projects" / "a" / "one.jsonl").read_text(encoding="utf-8") == "1"


def test_where_no_link_can_be_made_nothing_was_moved(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(home / "projects" / "a.jsonl", "mine")

    def refused(_target, link):
        # As Windows does on a drive that has none: the folder is made, and turning it into a link fails.
        link.mkdir()
        raise OSError(1, "Incorrect function")

    monkeypatch.setattr(sharing, "_link", refused)
    with pytest.raises(sharing.NoLinks, match="Incorrect"):
        share(own, home, ("projects",))
    assert sorted(path.name for path in home.iterdir()) == ["projects"]
    assert (home / "projects" / "a.jsonl").read_text(encoding="utf-8") == "mine"
    # The trial went well, and the link itself did not: it is put back.
    tried = []

    def once(target, link):
        tried.append(link)
        if len(tried) > 1:
            refused(target, link)
        link.mkdir()

    monkeypatch.setattr(sharing, "_link", once)
    with pytest.raises(OSError, match="Incorrect") as refusal:
        share(own, home, ("projects",))
    assert not isinstance(refusal.value, sharing.NoLinks)
    assert sorted(path.name for path in home.iterdir()) == ["projects"]
    assert (home / "projects" / "a.jsonl").read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("without", ["own", "acc"])
def test_on_a_disk_that_gives_no_file_a_second_name_nothing_is_copied_or_moved(tmp_path, monkeypatch, without):
    """Folders can be linked there, and files cannot, as on some network drives: neither copied to it, nor parted there again."""
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "a.jsonl", "theirs")
    write(home / "projects" / "b.jsonl", "mine")
    real = os.link

    def refused(one, other, **more):
        if Path(other).is_relative_to(tmp_path / without):
            raise PermissionError(1, "Operation not permitted", str(one))
        real(one, other, **more)

    monkeypatch.setattr(sharing, "_BY_RENAMING", False)
    monkeypatch.setattr(sharing.os, "link", refused)
    with pytest.raises(sharing.NoLinks, match="Operation not permitted"):
        share(own, home, ("projects",))
    assert sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*") if path.is_file()) == [
        str(Path("acc", "projects", "b.jsonl")), str(Path("own", "projects", "a.jsonl")),
    ]
    assert not is_link(home / "projects") and [path.name for path in home.iterdir()] == ["projects"]


def test_an_account_that_has_nothing_yet_needs_no_second_names_where_the_others_are(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "a.jsonl", "theirs")
    home.mkdir()
    real = os.link

    def refused(one, other, **more):
        if Path(other).is_relative_to(own):
            raise PermissionError(1, "Operation not permitted", str(one))
        real(one, other, **more)

    monkeypatch.setattr(sharing, "_BY_RENAMING", False)
    monkeypatch.setattr(sharing.os, "link", refused)
    share(own, home, ("projects",))
    part(own, home, ("projects",), ("a",))
    assert (home / "projects" / "a.jsonl").read_text(encoding="utf-8") == "theirs"


@pytest.mark.parametrize("number", ["ENOSPC", "EEXIST"])
def test_where_the_disk_is_full_it_is_not_said_that_it_has_no_links(tmp_path, monkeypatch, number):
    import errno

    from nekopower.outside import sharing

    def refused(*_names):
        raise OSError(getattr(errno, number), "no")

    write(tmp_path / "acc" / "projects" / "a.jsonl", "mine")
    monkeypatch.setattr(sharing, "_link", refused)
    with pytest.raises(OSError) as refusal:
        share(tmp_path / "own", tmp_path / "acc", ("projects",))
    assert refusal.value.errno == getattr(errno, number) and not isinstance(refusal.value, sharing.NoLinks)


def test_with_second_names_they_are_shared_and_parted_as_well(tmp_path, monkeypatch):
    """The way of the systems on which a file that is renamed replaces the one that is there."""
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s-1.jsonl", "1\n")
    write(home / "projects" / "s-1.jsonl", "1\n2\n")
    write(home / "projects" / "s-2.jsonl", "mine\n")
    monkeypatch.setattr(sharing, "_BY_RENAMING", False)
    assert share(own, home, ("projects",)).differing == []
    part(own, home, ("projects",), ("s-2",))
    assert {path.name: path.read_text(encoding="utf-8") for path in (own / "projects").iterdir()} == {"s-1.jsonl": "1\n2\n", "s-2.jsonl": "mine\n"}
    assert {path.name: path.read_text(encoding="utf-8") for path in (home / "projects").iterdir()} == {"s-2.jsonl": "mine\n"}
    assert sorted(path.name for path in home.iterdir()) == ["projects", "projects.before-sharing"]


def test_what_is_written_as_it_is_copied_is_copied_too(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(home / "projects" / "a.jsonl", "1\n")
    real, times = sharing._copy_in, []

    def copy(source, target, **more):
        found = real(source, target, **more)
        times.append(source)
        if len(times) == 1:
            write(source / "a.jsonl", "1\n2\n")
        return found

    monkeypatch.setattr(sharing, "_copy_in", copy)
    done = share(own, home, ("projects",))
    assert (own / "projects" / "a.jsonl").read_text(encoding="utf-8") == "1\n2\n" and done.differing == []


def test_folders_that_are_linked_the_other_way_round_are_left_as_they_are(tmp_path):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(home / "projects" / "a.jsonl", "1")
    own.mkdir()
    sharing._link(home / "projects", own / "projects")
    assert share(own, home, ("projects",)).kept == []
    assert (own / "projects" / "a.jsonl").read_text(encoding="utf-8") == "1" and not is_link(home / "projects")


def test_where_a_later_folder_fails_those_before_it_are_put_back(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home, other = tmp_path / "own", tmp_path / "acc", tmp_path / "other"
    write(home / "projects" / "a.jsonl", "mine")
    write(other / "b.json", "theirs")
    sharing._link(other, home / "todos")
    real = sharing._try_link

    def refused(target, link):
        if link.name == "plans":
            raise OSError(5, "in use")
        real(target, link)

    monkeypatch.setattr(sharing, "_try_link", refused)
    with pytest.raises(OSError, match="in use"):
        share(own, home, ("projects", "todos", "plans"))
    assert not is_link(home / "projects") and (home / "projects" / "a.jsonl").read_text(encoding="utf-8") == "mine"
    # One that led elsewhere leads there again.
    assert is_link(home / "todos") and (home / "todos" / "b.json").exists()
    assert sorted(path.name for path in home.iterdir()) == ["projects", "todos"]


def test_one_that_was_gone_on_with_after_sharing_failed_is_there_whole_the_next_time(tmp_path):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(home / "projects" / "s.jsonl", "1\n2\n")
    write(home / "projects" / "t.jsonl", "mine\n")
    write(own / "projects" / "t.jsonl", "their\n")
    sharing.undo(share(own, home, ("projects",)))
    assert not is_link(home / "projects")
    write(home / "projects" / "s.jsonl", "1\n2\n3\n")
    done = share(own, home, ("projects",))
    assert (own / "projects" / "s.jsonl").read_text(encoding="utf-8") == "1\n2\n3\n"
    # What does not go on from what is there is another, and stays where it was.
    assert done.differing == ["t.jsonl"] and (own / "projects" / "t.jsonl").read_text(encoding="utf-8") == "their\n"


def test_an_empty_folder_that_will_not_go_does_not_keep_the_link_from_being_known(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    (home / "projects").mkdir(parents=True)
    real = sharing.os.rmdir

    def held(path, *more):
        if str(path).endswith(sharing.KEPT):
            raise PermissionError(13, "in use")
        real(path, *more)

    monkeypatch.setattr(sharing.os, "rmdir", held)
    done = share(own, home, ("projects",))
    assert is_link(home / "projects") and len(done.made) == 1
    sharing.undo(done)
    assert not is_link(home / "projects") and (home / "projects").is_dir()


@pytest.mark.parametrize("stuck", ["projects", "todos"])
def test_where_one_folder_cannot_be_parted_all_are_linked_as_they_were(tmp_path, monkeypatch, stuck):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s-1.jsonl", "1")
    home.mkdir()
    share(own, home, ("projects", "todos"))
    real = sharing.os.rename

    def held(one, other):
        # A program has something in the copy open.
        if str(one).endswith(".parting") and Path(other).name == stuck:
            raise PermissionError(13, "in use")
        real(one, other)

    monkeypatch.setattr(sharing.os, "rename", held)
    with pytest.raises(PermissionError):
        part(own, home, ("projects", "todos"), ("s-1",))
    assert shares(own, home, ("projects", "todos")) and (home / "projects" / "s-1.jsonl").read_text(encoding="utf-8") == "1"
    # What was the account's own for a moment is not removed: something may be written to it still.
    beside = ["projects.parting"] if stuck == "todos" else []
    assert sorted(path.name for path in home.iterdir()) == sorted(["projects", "todos", *beside])
    monkeypatch.setattr(sharing.os, "rename", real)
    part(own, home, ("projects", "todos"), ("s-1",))
    assert not is_link(home / "projects") and (home / "projects" / "s-1.jsonl").read_text(encoding="utf-8") == "1"


def test_what_was_copied_stays_where_neither_it_nor_the_link_can_be_put_there(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s-1.jsonl", "1")
    home.mkdir()
    share(own, home, ("projects",))

    real = sharing.os.rename

    def refused(*_paths):
        raise PermissionError(13, "in use")

    def held(one, other):
        return refused() if Path(other) == home / "projects" else real(one, other)

    monkeypatch.setattr(sharing.os, "rename", held)
    monkeypatch.setattr(sharing, "_link", refused)
    left = sharing.Shared()
    with pytest.raises(PermissionError):
        part(own, home, ("projects",), ("s-1",), left)
    # Where they are is told. They are nobody's alone.
    assert (left.kept, left.partly, left.differing) == ([str(home / "projects.parting")], [], [])
    assert (home / "projects.parting" / "s-1.jsonl").read_text(encoding="utf-8") == "1"
    assert (own / "projects" / "s-1.jsonl").read_text(encoding="utf-8") == "1"


@pytest.mark.parametrize("what", ["new", "longer", "another", "another of one size and one time"])
def test_what_was_written_as_it_was_parted_is_not_lost_where_it_is_linked_again(tmp_path, monkeypatch, what):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s-1.jsonl", "1\n")
    home.mkdir()
    share(own, home, ("projects", "todos"))
    real = sharing.os.rename
    name, text = {"new": ("s-2.jsonl", "mine\n"), "longer": ("s-1.jsonl", "1\n2\n"), "another": ("s-1.jsonl", "not that\n")}.get(what, ("s-1.jsonl", "2\n"))

    def held(one, other):
        if str(one).endswith(".parting") and Path(other).name == "todos":
            # The first is the account's own by now: a terminal the host knows nothing of writes to it.
            write(home / "projects" / name, text)
            if what.endswith("time"):
                at = (own / "projects" / name).stat()
                os.utime(home / "projects" / name, ns=(at.st_atime_ns, at.st_mtime_ns))
            raise PermissionError(13, "in use")
        real(one, other)

    monkeypatch.setattr(sharing.os, "rename", held)
    left = sharing.Shared()
    with pytest.raises(PermissionError):
        part(own, home, ("projects", "todos"), ("s-1",), left)
    assert shares(own, home, ("projects", "todos"))
    # Where it is, is told, and how much of it is not with the others'.
    assert (left.kept, left.partly) == ([str(home / "projects.parting")], [])
    assert left.differing == (["s-1.jsonl"] if what.startswith("another") else [])
    assert (home / "projects.parting" / name).read_text(encoding="utf-8") == text
    assert (own / "projects" / name).read_text(encoding="utf-8") == ("1\n" if what.startswith("another") else text)


def test_where_it_cannot_be_gone_through_as_it_is_linked_again_what_was_found_is_told_and_that_it_is_not_all(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s-1.jsonl", "1\n")
    home.mkdir()
    share(own, home, ("projects", "todos"))
    real = sharing.os.rename

    def full(*_what):
        raise OSError(28, "No space left on device")

    def held(one, other):
        if str(one).endswith(".parting") and Path(other).name == "todos":
            write(home / "projects" / "s-1.jsonl", "not that\n")
            # (Folders are gone into after the files beside them.)
            write(home / "projects" / "below" / "s-2.jsonl", "mine\n")
            monkeypatch.setattr(sharing.shutil, "copyfileobj", full)
            raise PermissionError(13, "in use")
        real(one, other)

    monkeypatch.setattr(sharing.os, "rename", held)
    left = sharing.Shared()
    with pytest.raises(PermissionError):
        part(own, home, ("projects", "todos"), ("s-1",), left)
    aside = home / "projects.parting"
    assert (left.kept, left.partly, left.differing) == ([str(aside)], [str(aside)], ["s-1.jsonl"])
    assert shares(own, home, ("projects", "todos")) and not (own / "projects" / "below" / "s-2.jsonl").exists()
    assert (aside / "below" / "s-2.jsonl").read_text(encoding="utf-8") == "mine\n"


def test_one_that_cannot_be_read_keeps_none_after_it_from_being_put_with_the_others_again(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s-1.jsonl", "1\n")
    home.mkdir()
    share(own, home, ("projects", "todos"))
    rename, opens = sharing.os.rename, open

    def held(one, other):
        if str(one).endswith(".parting") and Path(other).name == "todos":
            write(home / "projects" / "below" / "s-2.jsonl", "mine\n")
            raise PermissionError(13, "in use")
        rename(one, other)

    def locked(path, *more, **named):
        # A program has it, and lets nobody else.
        if Path(path) == home / "projects.parting" / "s-1.jsonl":
            raise PermissionError(13, "locked")
        return opens(path, *more, **named)

    monkeypatch.setattr(sharing.os, "rename", held)
    monkeypatch.setattr(sharing.filecmp, "open", locked, raising=False)
    left = sharing.Shared()
    with pytest.raises(PermissionError, match="in use"):
        part(own, home, ("projects", "todos"), ("s-1",), left)
    assert left.kept == left.partly == [str(home / "projects.parting")] and left.differing == []
    assert (own / "projects" / "below" / "s-2.jsonl").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize("mine", ["", "2\n"])
def test_what_is_written_to_the_shared_one_as_it_is_copied_is_not_written_over(tmp_path, monkeypatch, mine):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(home / "projects" / "s.jsonl", "1\n")
    real = sharing._copy_in

    def copy(source, target, *, again=False, **more):
        if again:
            # Once it was copied, and before it is looked at again: a terminal goes on in the one that is shared now.
            with (own / "projects" / "s.jsonl").open("a", encoding="utf-8", newline="\n") as file:
                file.write("theirs\n")
            with (source / "s.jsonl").open("a", encoding="utf-8", newline="\n") as file:
                file.write(mine)
        return real(source, target, again=again, **more)

    monkeypatch.setattr(sharing, "_copy_in", copy)
    done = share(own, home, ("projects",))
    assert (own / "projects" / "s.jsonl").read_text(encoding="utf-8") == "1\ntheirs\n"
    # Where both went on, the user is told, and has the other in what was put aside.
    assert done.differing == (["s.jsonl"] if mine else [])
    assert (home / "projects.before-sharing" / "s.jsonl").read_text(encoding="utf-8") == "1\n" + mine


def test_where_the_host_went_away_before_there_was_a_link_what_was_put_aside_is_brought_over(tmp_path):
    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s-1.jsonl", "1\n")
    write(home / "projects.before-sharing" / "s-1.jsonl", "1\n2\n")
    write(home / "projects.before-sharing" / "s-2.jsonl", "mine\n")
    share(own, home, ("projects",))
    assert is_link(home / "projects")
    assert [(own / "projects" / name).read_text(encoding="utf-8") for name in ("s-1.jsonl", "s-2.jsonl")] == ["1\n2\n", "mine\n"]


def test_of_several_that_were_put_aside_the_longest_is_what_is_shared(tmp_path):
    own, home = tmp_path / "own", tmp_path / "acc"
    (own / "projects").mkdir(parents=True)
    # As they are gone through: a shorter one comes before the longest, and another after it.
    for ending, text in (("", "1\n2\n"), ("-2", "1\n2\n3\n"), ("-3", "1\n")):
        write(home / f"projects.before-sharing{ending}" / "s.jsonl", text)
    done = share(own, home, ("projects",))
    assert (own / "projects" / "s.jsonl").read_text(encoding="utf-8") == "1\n2\n3\n" and done.differing == []


@pytest.mark.parametrize("when", ["before it is decided", "after it is decided"])
def test_what_is_written_to_the_shared_one_as_it_is_brought_on_stays(tmp_path, monkeypatch, when):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s.jsonl", "1\n")
    write(home / "projects" / "s.jsonl", "1\n2\n")

    def says():
        with (own / "projects" / "s.jsonl").open("a", encoding="utf-8") as file:
            file.write("theirs\n")

    name, real, times = "_goes_on" if when.startswith("before") else "_to_append", None, []
    real = getattr(sharing, name)

    def meanwhile(*args):
        found = real(*args) if name == "_goes_on" else None
        if not times:
            times.append(args)
            says()
        return found if name == "_goes_on" else real(*args)

    monkeypatch.setattr(sharing, name, meanwhile)
    done = share(own, home, ("projects",))
    told = (own / "projects" / "s.jsonl").read_text(encoding="utf-8")
    # It is noticed either way: nothing is written to it, and the user is told.
    assert (told, done.differing) == ("1\ntheirs\n", ["s.jsonl"])
    assert (home / "projects.before-sharing" / "s.jsonl").read_text(encoding="utf-8") == "1\n2\n"
    assert not list(own.rglob("*.copying"))


@pytest.mark.parametrize("what", ["full before", "full half way", "said meanwhile"])
def test_where_the_disk_is_full_no_half_of_a_line_is_left_at_the_end(tmp_path, monkeypatch, what):
    import errno
    import json
    from collections import namedtuple

    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    lines = [json.dumps({"n": number, "text": "x" * 30}) + "\n" for number in range(100)]
    write(own / "projects" / "s.jsonl", lines[0])
    write(home / "projects" / "s.jsonl", "".join(lines))
    shared, real = own / "projects" / "s.jsonl", sharing._to_append
    before = shared.read_bytes()

    def says(text):
        with real(shared) as terminal:
            terminal.write((json.dumps({"said": text}) + "\n").encode())

    class Full:
        """Takes as much as goes in, as the system does."""

        def __init__(self, path):
            self.file = real(path)

        def __enter__(self):
            return self

        def __exit__(self, *_what):
            self.file.close()

        def tell(self):
            return self.at

        def write(self, piece):
            wrote = self.file.write(piece[:1300])
            self.at = self.file.tell()
            if what == "said meanwhile":
                says("just then")
            return wrote

    if what == "full before":
        monkeypatch.setattr(sharing.shutil, "disk_usage", lambda _path: namedtuple("usage", "free")(100))
    else:
        monkeypatch.setattr(sharing, "_to_append", Full)
    with pytest.raises(OSError) as refused:
        share(own, home, ("projects",))
    assert refused.value.errno == errno.ENOSPC and not is_link(home / "projects")
    assert shared.read_bytes().startswith(before)
    if what == "full before":
        assert shared.read_bytes() == before
    # Whatever is said there from now on can be read, and so can all that is there.
    says("next")
    rows = [json.loads(line) for line in shared.read_text(encoding="utf-8").splitlines() if line]
    assert [row["said"] for row in rows if "said" in row] == [*(["just then"] if what == "said meanwhile" else []), "next"]
    whole = [row["n"] for row in rows if "n" in row]
    assert whole == list(range(len(whole))) and (len(whole) == 1) is (what == "full before")


def test_a_session_with_a_folder_of_its_own_says_that_the_disk_is_full_as_it_is_parted(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s-1" / "wire.jsonl", "1\n")
    home.mkdir()
    share(own, home, ("projects",))

    def full(*_what):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sharing.shutil, "copyfileobj", full)
    with pytest.raises(OSError) as refused:
        part(own, home, ("projects",), ("s-1",))
    assert refused.value.errno == 28 and is_link(home / "projects")
    monkeypatch.undo()
    part(own, home, ("projects",), ("s-1",))
    assert (home / "projects" / "s-1" / "wire.jsonl").read_text(encoding="utf-8") == "1\n"


def test_a_copy_that_could_not_be_made_leaves_nothing_behind(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(home / "projects" / "s.jsonl", "1\n")

    def full(_one, other, *_more):
        other.write(b"1")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sharing.shutil, "copyfileobj", full)
    with pytest.raises(OSError, match="No space"):
        share(own, home, ("projects",))
    assert [path for path in own.rglob("*") if path.is_file()] == [] and not is_link(home / "projects")


def test_whatever_goes_wrong_what_was_linked_is_put_back(tmp_path, monkeypatch):
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(home / "projects" / "s.jsonl", "1\n")
    write(home / "todos" / "t.json", "{}")
    real = sharing._copy_in

    def copy(source, *more, **how):
        if source.name.startswith("todos"):
            raise MemoryError
        return real(source, *more, **how)

    monkeypatch.setattr(sharing, "_copy_in", copy)
    with pytest.raises(MemoryError):
        share(own, home, ("projects", "todos"))
    assert not is_link(home / "projects") and (home / "projects" / "s.jsonl").read_text(encoding="utf-8") == "1\n"


def test_one_that_the_user_linked_elsewhere_is_not_taken_for_a_shared_one(tmp_path):
    from nekopower.outside import sharing

    own, home, other = tmp_path / "own", tmp_path / "acc", tmp_path / "other"
    for folder in (own / "projects", home, other):
        folder.mkdir(parents=True)
    sharing._link(other, home / "projects")
    assert not shares(own, home, ("projects",)) and sharing.is_elsewhere(own, home, ("projects",))
    share(own, home, ("projects",))
    assert shares(own, home, ("projects",)) and not sharing.is_elsewhere(own, home, ("projects",))


def test_what_is_brought_on_is_not_torn_by_what_another_program_writes_meanwhile(tmp_path, monkeypatch):
    import json

    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    first, more = json.dumps({"n": 0}) + "\n", [json.dumps({"n": number, "text": "x" * 997}) + "\n" for number in range(1, 2600)]
    write(own / "projects" / "s.jsonl", first)
    write(home / "projects" / "s.jsonl", "".join([first, *more]))
    real, said = sharing._to_append, []

    class Told:
        """Has a terminal say something in it after each write."""

        def __init__(self, path):
            self.path, self.file = path, real(path)

        def __enter__(self):
            return self

        def __exit__(self, *_what):
            self.file.close()

        def tell(self):
            return self.at

        def write(self, piece):
            wrote = self.file.write(piece)
            self.at = self.file.tell()
            said.append(f"theirs {len(said)}")
            with real(self.path) as terminal:
                terminal.write((json.dumps({"said": said[-1]}) + "\n").encode())
            return wrote

    monkeypatch.setattr(sharing, "_to_append", Told)
    # What each of them said after they were the same is in one now, and the user is told of it.
    assert share(own, home, ("projects",)).differing == ["s.jsonl"]
    rows = [json.loads(line) for line in (own / "projects" / "s.jsonl").read_text(encoding="utf-8").splitlines() if line]
    assert [row["n"] for row in rows if "n" in row] == list(range(2600)) and [row["said"] for row in rows if "said" in row] == said


def test_a_program_that_has_one_open_all_the_time_goes_on_writing_to_the_one_that_is_shared(tmp_path):
    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s.jsonl", "1\n")
    write(home / "projects" / "s.jsonl", "1\n2\n")
    with (own / "projects" / "s.jsonl").open("a", encoding="utf-8") as file:
        share(own, home, ("projects",))
        # A file put in the place of this one would have none of it.
        file.write("said long after\n")
    assert (own / "projects" / "s.jsonl").read_text(encoding="utf-8") == "1\n2\nsaid long after\n"


@pytest.mark.parametrize("by_renaming", sorted({False, os.name == "nt"}))
def test_one_that_came_to_be_as_it_was_copied_is_not_written_over(tmp_path, monkeypatch, by_renaming):
    from nekopower.outside import sharing

    monkeypatch.setattr(sharing, "_BY_RENAMING", by_renaming)
    own, home = tmp_path / "own", tmp_path / "acc"
    write(home / "projects" / "s.jsonl", "1\n")
    real = sharing.shutil.copyfileobj

    def slow(one, other, *more):
        real(one, other, *more)
        write(own / "projects" / "s.jsonl", "theirs\n")

    monkeypatch.setattr(sharing.shutil, "copyfileobj", slow)
    done = share(own, home, ("projects",))
    assert (own / "projects" / "s.jsonl").read_text(encoding="utf-8") == "theirs\n" and done.differing == ["s.jsonl"]
    assert not list(own.rglob("*.copying"))


def test_two_of_one_size_that_differ_are_both_kept(tmp_path):
    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s.jsonl", "1\na\n")
    write(home / "projects" / "s.jsonl", "1\nb\n")
    done = share(own, home, ("projects",))
    assert done.differing == ["s.jsonl"] and (own / "projects" / "s.jsonl").read_text(encoding="utf-8") == "1\na\n"
    assert (home / "projects.before-sharing" / "s.jsonl").read_text(encoding="utf-8") == "1\nb\n"


def test_what_is_written_at_the_end_is_never_over_what_another_program_wrote_there(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from nekopower.outside.sharing import _to_append

    path = tmp_path / "s.jsonl"
    path.write_bytes(b"first\n")

    def writes(who):
        with _to_append(path) as file:
            for number in range(1500):
                file.write(f"{who}:{number}:{'x' * (number % 50)}\n".encode())

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(writes, range(4)))
    there = path.read_bytes().decode().splitlines()
    assert there[0] == "first" and len(there) == 6001
    assert set(there[1:]) == {f"{who}:{number}:{'x' * (number % 50)}" for who in range(4) for number in range(1500)}


def test_whatever_is_written_meanwhile_is_found_somewhere(tmp_path):
    """The promise of this module: two terminals write to both all the time, as they are shared and parted over and over."""
    import threading
    import time

    from nekopower.outside.sharing import _to_append

    own, home = tmp_path / "own", tmp_path / "acc"
    for name in ("s-1", "s-2"):
        write(own / "projects" / "a" / f"{name}.jsonl", f"begin {name}\n")
        write(home / "projects" / "a" / f"{name}.jsonl", f"begin {name}\n")
    said, over = [], threading.Event()

    def terminal(who, folder):
        number = 0
        while not over.is_set():
            number += 1
            # In one that is there, or in a new one, in a folder it makes where there is none.
            path = folder / "projects" / "a" / (f"s-{number % 2 + 1}.jsonl" if number % 20 else f"{who}-{number}.jsonl")
            line = f"{who} says {number}"
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                with _to_append(path) as file:
                    file.write(f"{line}\n".encode())
                said.append(line)
            except OSError:
                # As it would be told: it was not written.
                pass
            time.sleep(0.004)

    terminals = [threading.Thread(target=terminal, args=each) for each in (("mine", own), ("theirs", home))]
    for each in terminals:
        each.start()
    did = {"share": 0, "part": 0}
    until = time.monotonic() + 3
    while time.monotonic() < until:
        for name, change in (("share", lambda: share(own, home, ("projects",))), ("part", lambda: part(own, home, ("projects",), ("s-1", "s-2")))):
            linked = is_link(home / "projects")
            try:
                change()
                did[name] += linked is (name == "part")
            except OSError:
                # Something had it open: all is as it was.
                pass
    over.set()
    for each in terminals:
        each.join()
    there = "\n".join(path.read_text(encoding="utf-8") for path in tmp_path.rglob("*.jsonl") if path.is_file())
    lost = set(said) - set(there.splitlines())
    assert not lost and len(said) > 100 and min(did.values()) > 0, (sorted(lost)[:5], len(lost), len(said), did)


def test_where_half_a_line_cannot_be_blanked_it_is_still_the_disk_that_is_full(tmp_path, monkeypatch):
    import errno
    import io

    from nekopower.outside import sharing

    path = tmp_path / "s.jsonl"
    path.write_bytes(b"1\nha")
    real = Path.open

    def refused(self, mode="r", *more, **named):
        if mode == "r+b":
            raise PermissionError(13, "in use")
        return real(self, mode, *more, **named)

    class Full(io.BytesIO):
        def write(self, piece):
            return super().write(piece[:2])

    monkeypatch.setattr(Path, "open", refused)
    with pytest.raises(OSError) as full:
        sharing._add(Full(), path, b"half\n")
    assert full.value.errno == errno.ENOSPC


def test_a_folder_the_user_linked_elsewhere_stays_so_as_the_others_are_parted(tmp_path):
    from nekopower.outside import sharing

    own, home, other = tmp_path / "own", tmp_path / "acc", tmp_path / "other"
    write(own / "projects" / "s-1.jsonl", "1")
    write(other / "s-2.jsonl", "2")
    home.mkdir()
    share(own, home, ("projects", "todos"))
    sharing._unlink(home / "projects")
    sharing._link(other, home / "projects")
    assert [link.name for link, _target in part(own, home, ("projects", "todos"), ("s-1",))] == ["todos"]
    assert is_link(home / "projects") and (home / "projects" / "s-2.jsonl").read_text(encoding="utf-8") == "2"
    assert not is_link(home / "todos")


@pytest.mark.parametrize("when", ["before", "between"])
def test_what_another_program_says_as_one_is_brought_on_is_told_of(tmp_path, monkeypatch, when):
    """Also the last time it is looked at, after which nobody compares them again."""
    from nekopower.outside import sharing

    one, other = tmp_path / "mine.jsonl", tmp_path / "shared.jsonl"
    write(one, "1\n2\n3\n")
    write(other, "1\n")
    real = sharing._to_append

    class Told:
        def __init__(self, path):
            self.file = real(path)
            if when == "before":
                self.says()

        def says(self):
            with real(other) as terminal:
                terminal.write(b"theirs\n")

        def __enter__(self):
            return self

        def __exit__(self, *_what):
            self.file.close()

        def tell(self):
            return self.file.tell()

        def write(self, piece):
            if when == "between":
                self.says()
            return self.file.write(piece)

    monkeypatch.setattr(sharing, "_to_append", Told)
    assert not sharing._brought_on(one, other)
    # Looked at in time, it is not written to at all.
    assert other.read_bytes().split() == ([b"1", b"theirs"] if when == "before" else [b"1", b"theirs", b"2", b"3"])
    monkeypatch.undo()
    write(other, "1\n")
    assert sharing._brought_on(one, other) and other.read_bytes() == one.read_bytes()


def test_a_file_of_the_users_is_not_taken_for_a_copy_that_was_begun(tmp_path):
    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s.jsonl.copying", "the user's\n")
    write(home / "projects" / "s.jsonl", "1\n")
    assert share(own, home, ("projects",)).differing == []
    assert (own / "projects" / "s.jsonl.copying").read_text(encoding="utf-8") == "the user's\n"
    assert sorted(path.name for path in own.rglob("*") if path.is_file()) == ["s.jsonl", "s.jsonl.copying"]


@pytest.mark.parametrize("finished", [True, False])
def test_half_of_a_line_is_not_brought_on(tmp_path, monkeypatch, finished):
    """What is written there next would be on that same line, and neither could be read."""
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s.jsonl", '{"n": 1}\n')
    write(home / "projects" / "s.jsonl", '{"n": 1}\n{"n": 2}\n{"n":')
    real = sharing._link

    def linked(target, link):
        if finished and link.name == "projects":
            # Its program gets to the end of the line before it is looked at once more.
            with (home / "projects.before-sharing" / "s.jsonl").open("a", encoding="utf-8", newline="") as file:
                file.write(" 3}\n")
        real(target, link)

    monkeypatch.setattr(sharing, "_link", linked)
    done = share(own, home, ("projects",))
    told = (own / "projects" / "s.jsonl").read_text(encoding="utf-8")
    if finished:
        assert (told, done.differing) == ('{"n": 1}\n{"n": 2}\n{"n": 3}\n', [])
    else:
        # All that is whole is there, and the user is told that it is not all.
        assert (told, done.differing) == ('{"n": 1}\n{"n": 2}\n', ["s.jsonl"])


@pytest.mark.parametrize("what", ["brought on", "written to meanwhile", "written to as it is dated", "nothing whole to bring"])
def test_one_that_ends_in_half_a_line_is_as_old_as_what_was_brought_on_to_it(tmp_path, monkeypatch, what):
    """A list goes by that, and whether the last turn of it is taken to be going on still."""
    from nekopower.outside import sharing

    own, home = tmp_path / "own", tmp_path / "acc"
    shared, mine = own / "projects" / "s.jsonl", home / "projects" / "s.jsonl"
    write(shared, "1\n" if what != "nothing whole to bring" else "1\n2\n")
    write(mine, '1\n2\n{"n":')
    earlier, later = 1_700_000_000, 1_700_086_400
    os.utime(shared, (earlier, earlier))
    os.utime(mine, (later, later))
    real, dated, said_there = sharing._add, os.utime, []

    def says():
        if not said_there:
            said_there.append(True)
            with shared.open("ab") as terminal:
                terminal.write(b"theirs\n")

    def add(file, path, lines):
        real(file, path, lines)
        if what == "written to meanwhile":
            says()

    def utime(path, *times, **named):
        if what == "written to as it is dated" and path == shared:
            says()
        dated(path, *times, **named)

    monkeypatch.setattr(sharing, "_add", add)
    monkeypatch.setattr(os, "utime", utime)
    done = share(own, home, ("projects",))
    # That it is not all is told each time.
    assert done.differing == ["s.jsonl"]
    said, at = shared.read_bytes().split(), shared.stat().st_mtime
    if what.startswith("written to"):
        # What was said there just now is as new as it is.
        assert said == [b"1", b"2", b"theirs"] and at > later
    else:
        assert (said, at) == ([b"1", b"2"], later if what == "brought on" else earlier)


def test_what_two_files_of_these_names_had_before_is_not_taken_for_what_they_have(tmp_path):
    """What was put aside is removed by the user, and the next is called the same."""
    from nekopower.outside import sharing

    mine, shared = tmp_path / "projects.parting", tmp_path / "projects"
    for text, differing in (("1\n", []), ("2\n", ["s.jsonl"])):
        write(mine / "s.jsonl", text)
        write(shared / "s.jsonl", "1\n")
        for folder in (mine, shared):
            os.utime(folder / "s.jsonl", (1_800_000_000, 1_800_000_000))
        assert sharing._copy_in(mine, shared) == differing


def test_a_file_that_does_not_go_by_lines_is_brought_on_whole(tmp_path):
    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "plans" / "p.md", "# Plan\n")
    write(home / "plans" / "p.md", "# Plan\n- one\n- two")
    assert share(own, home, ("plans",)).differing == []
    assert (own / "plans" / "p.md").read_text(encoding="utf-8") == "# Plan\n- one\n- two"


@pytest.mark.parametrize("left", ["1\n2\n", "1\n2\n3"])
def test_one_that_is_made_shorter_as_it_is_brought_on_is_let_be(tmp_path, monkeypatch, left):
    """By its own program, just then: what is waited for never comes, and an account is held for as long as this takes."""
    from nekopower.outside import sharing

    one, other = tmp_path / "mine.jsonl", tmp_path / "shared.jsonl"
    one.write_bytes(b"1\n2\n3\n4\n")
    other.write_bytes(b"1\n")
    before, added = sharing._to_append, []

    def opened(path):
        added.append(path)
        return before(path)

    class Shorter:
        """What it has is less from the first line on that is read of it."""

        def __init__(self, file):
            self.file = file

        def __getattr__(self, name):
            return getattr(self.file, name)

        def __enter__(self):
            return self

        def __exit__(self, *_what):
            self.file.close()

        def readlines(self, hint):
            if one.stat().st_size > len(left):
                at = self.file.tell()
                with one.open("r+b") as program:
                    program.truncate(len(left))
                self.file.seek(at)
            told = self.file.readlines(hint)
            calls.append(told)
            assert len(calls) < 5, "it goes on for ever"
            return told

    calls, open_it = [], Path.open

    def opens(self, mode="r", *more, **named):
        file = open_it(self, mode, *more, **named)
        return Shorter(file) if self == one and mode == "rb" and added else file

    monkeypatch.setattr(sharing, "_to_append", opened)
    monkeypatch.setattr(sharing, "_goes_on", lambda *_two: added.append(None) or 2)
    monkeypatch.setattr(Path, "open", opens)
    # It has all there is by then, but for a line that is cut off.
    assert sharing._brought_on(one, other) is left.endswith("\n")
    monkeypatch.undo()
    assert other.read_bytes() == b"1\n2\n"


def test_what_is_left_of_one_backup_is_told_of_though_another_has_the_same(tmp_path):
    own, home = tmp_path / "own", tmp_path / "acc"
    write(own / "projects" / "s.jsonl", "1\n2\n")
    # The host went away twice, before there was a link in the place of the folder.
    write(home / "projects.before-sharing" / "s.jsonl", "1\nanother\n")
    write(home / "projects.before-sharing-2" / "s.jsonl", "1\n2\n")
    assert share(own, home, ("projects",)).differing == ["s.jsonl"]
    assert (own / "projects" / "s.jsonl").read_text(encoding="utf-8") == "1\n2\n"


@pytest.mark.parametrize("left", [False, True])
def test_two_of_one_size_and_one_time_that_differ_are_told_of(tmp_path, left):
    own, home = tmp_path / "own", tmp_path / "acc"
    mine = home / ("projects.before-sharing" if left else "projects") / "s.jsonl"
    write(own / "projects" / "s.jsonl", "1\nyour\n")
    write(mine, "1\nmine\n")
    for path in (own / "projects" / "s.jsonl", mine):
        os.utime(path, (1_800_000_000, 1_800_000_000))
    assert share(own, home, ("projects",)).differing == ["s.jsonl"]
    assert (home / "projects.before-sharing" / "s.jsonl").read_text(encoding="utf-8") == "1\nmine\n"
