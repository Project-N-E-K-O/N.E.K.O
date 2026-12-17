#!/usr/bin/env python3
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

"""Static check: requirements.txt must list exactly the packages in uv.lock.

Why this exists
---------------
``requirements.txt`` is generated from ``uv.lock`` (see its header) for people
who install with ``pip install -r``. Nothing in the repository installs from
it, so when the two drift apart no build or test notices. That happened in
#4344: a Dependabot batch update edited 50 versions in ``requirements.txt``
without the matching ``uv.lock`` change, and the file stayed wrong until
#4464 measured it.

What is compared
----------------
The set of ``(package, version)`` pairs on both sides:

* from ``requirements.txt``: every ``name==version`` line, plus local wheel
  paths (``./deps/<name>-<version>-....whl``); comments, blank lines and the
  ``-e .`` line for the project itself are skipped;
* from ``uv.lock``: every package reachable from the project's own
  ``dependencies`` (following extras such as ``httpx[socks]``), which is what
  ``uv export --no-dev`` writes out. Dependency groups (``dev``,
  ``plugin-tools`` and so on) are not followed.

Environment markers (``; sys_platform == 'win32'`` and so on) are not
compared. ``uv export`` derives them from the lock, and different uv releases
write the same condition differently (``platform_release >= '12.0'`` versus
``>= '12'``, factored versus expanded ``and``/``or``), so comparing them would
turn every uv upgrade into a failure without the file being any less correct.

The check reads only the two files: it does not run uv and needs no network.

Known limits
------------
* Reachability ignores the markers on dependency edges. If the lock ever
  holds a package that can only be reached through mutually exclusive
  conditions, ``uv export`` leaves it out while this check expects it, and
  re-exporting will not clear the error. Today the two agree exactly (checked
  against uv 0.13.13). If that changes, compare with a fresh ``uv export`` and
  teach ``locked_packages`` to drop such packages.
* Only the line shapes ``uv export`` currently writes for this project are
  understood: ``name==version``, local ``.whl`` paths and ``-e .``. A local
  directory dependency (such as ``./deps/rapidocr_pillow``, today only in a
  dependency group) or a ``name @ git+...`` URL in the main dependencies would
  stop the check with exit code 2 ("unrecognized entry") until
  ``parse_requirements`` learns that shape.

Usage
-----
    python scripts/check_requirements_lock_sync.py

Exit codes: 0 in sync, 1 out of sync (the differences are printed), 2 a file
could not be read or parsed.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from collections import Counter
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent

EXPORT_COMMAND = "uv export --locked --no-hashes --no-dev -o requirements.txt"

_PIN_RE = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[^\s;]+)$")
# Wheel file names: {name}-{version}(-{build})?-{python}-{abi}-{platform}.whl
_WHEEL_RE = re.compile(r"^(?P<name>[^-/\\]+)-(?P<version>[^-]+)-.+\.whl$")


class ParseError(Exception):
    """A requirements.txt line or uv.lock entry this check does not understand."""


def canonical_name(name: str) -> str:
    """Normalize a package name the way PEP 503 does (case, ``-``/``_``/``.``)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_requirements(text: str) -> Counter[tuple[str, str]]:
    """Return the ``(name, version)`` pairs pinned by an exported requirements file."""
    pins: Counter[tuple[str, str]] = Counter()
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        requirement = line.split(";", 1)[0].strip()
        if requirement == "-e .":
            # The project itself.
            continue
        if requirement.startswith("-"):
            # Any other option line (another editable, -r, --index-url, ...)
            # is not something uv export writes here.
            raise ParseError(f"requirements.txt line {lineno}: unrecognized entry {raw!r}")
        match = _PIN_RE.match(requirement)
        if match is None:
            wheel = _WHEEL_RE.match(requirement.replace("\\", "/").rsplit("/", 1)[-1])
            if wheel is None:
                raise ParseError(f"requirements.txt line {lineno}: unrecognized entry {raw!r}")
            match = wheel
        pins[(canonical_name(match["name"]), match["version"])] += 1
    return pins


def _find_targets(
    packages_by_name: dict[str, list[dict]], edge: dict
) -> list[dict]:
    """Resolve one dependency edge of uv.lock to the package entries it names."""
    candidates = packages_by_name.get(canonical_name(edge["name"]), [])
    if "version" in edge:
        candidates = [pkg for pkg in candidates if pkg.get("version") == edge["version"]]
    if "source" in edge:
        candidates = [pkg for pkg in candidates if pkg.get("source") == edge["source"]]
    if not candidates:
        raise ParseError(f"uv.lock: dependency {edge!r} matches no [[package]] entry")
    # An edge without version/source is only written when the name is
    # unambiguous; if it were not, keeping every candidate errs on the side of
    # reporting a package as expected.
    return candidates


def locked_packages(lock: dict) -> set[tuple[str, str]]:
    """Return the ``(name, version)`` pairs ``uv export --no-dev`` would list."""
    packages = lock.get("package", [])
    packages_by_name: dict[str, list[dict]] = {}
    for pkg in packages:
        packages_by_name.setdefault(canonical_name(pkg["name"]), []).append(pkg)

    roots = [pkg for pkg in packages if pkg.get("source") == {"editable": "."}]
    if len(roots) != 1:
        raise ParseError(f"uv.lock: expected one editable project at '.', found {len(roots)}")
    root = roots[0]

    seen: set[int] = {id(root)}
    result: set[tuple[str, str]] = set()
    # Work items: (package entry, extras requested on the edge that reached it).
    queue: list[tuple[dict, tuple[str, ...]]] = [(root, ())]
    expanded: set[tuple[int, tuple[str, ...]]] = set()
    while queue:
        pkg, extras = queue.pop()
        key = (id(pkg), extras)
        if key in expanded:
            continue
        expanded.add(key)
        edges: list[dict] = list(pkg.get("dependencies", []))
        optional = pkg.get("optional-dependencies", {})
        for extra in extras:
            edges.extend(optional.get(extra, []))
        for edge in edges:
            for target in _find_targets(packages_by_name, edge):
                if id(target) not in seen:
                    seen.add(id(target))
                    result.add((canonical_name(target["name"]), target["version"]))
                queue.append((target, tuple(sorted(edge.get("extra", ())))))
    return result


def compare(
    requirements: Counter[tuple[str, str]], locked: set[tuple[str, str]]
) -> list[str]:
    """Describe every difference between the two sides; empty when in sync."""
    problems: list[str] = []
    for pin, count in sorted(requirements.items()):
        if count > 1:
            problems.append(f"listed {count} times in requirements.txt: {pin[0]}=={pin[1]}")

    pinned = set(requirements)
    only_req = pinned - locked
    only_lock = locked - pinned

    def by_name(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {}
        for name, version in pairs:
            grouped.setdefault(name, []).append(version)
        return {name: sorted(versions) for name, versions in grouped.items()}

    req_by_name = by_name(only_req)
    lock_by_name = by_name(only_lock)
    for name in sorted(req_by_name.keys() & lock_by_name.keys()):
        problems.append(
            f"version differs: {name} is {', '.join(req_by_name[name])} in requirements.txt"
            f" but {', '.join(lock_by_name[name])} in uv.lock"
        )
    for name in sorted(req_by_name.keys() - lock_by_name.keys()):
        for version in req_by_name[name]:
            problems.append(f"only in requirements.txt: {name}=={version}")
    for name in sorted(lock_by_name.keys() - req_by_name.keys()):
        for version in lock_by_name[name]:
            problems.append(f"missing from requirements.txt: {name}=={version} (in uv.lock)")
    return problems


def check(root: Path) -> list[str]:
    """Compare ``requirements.txt`` with ``uv.lock`` under *root*."""
    requirements = parse_requirements((root / "requirements.txt").read_text(encoding="utf-8-sig"))
    with (root / "uv.lock").open("rb") as handle:
        lock = tomllib.load(handle)
    return compare(requirements, locked_packages(lock))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="repository root holding requirements.txt and uv.lock (default: this checkout)",
    )
    args = parser.parse_args(argv)

    try:
        problems = check(args.root)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ParseError, KeyError) as exc:
        print(f"check_requirements_lock_sync: cannot compare: {exc!r}", file=sys.stderr)
        return 2

    if not problems:
        print("requirements.txt matches uv.lock.")
        return 0

    print(f"requirements.txt is out of sync with uv.lock ({len(problems)} differences):")
    for problem in problems:
        print(f"  - {problem}")
    print()
    print("uv.lock is the source of truth (tests, packaging and Docker install from it).")
    print("Regenerate requirements.txt from it, without changing uv.lock:")
    print()
    print(f"    {EXPORT_COMMAND}")
    print()
    print("Use a recent uv; CI installs the latest release. Older releases can leave out")
    print("packages that the lock contains (uv 0.11.4 drops pyobjc-framework-pubsub).")
    print("If uv.lock itself is stale, `--locked` fails: run `uv lock` first, then export.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
