#!/usr/bin/env python3
"""Compare the table of the agents the host installs with what npm and nodejs.org publish; print one for other versions.

    python scripts/check_agent_releases.py
        every file of nekopower/acp/releases.py: size, unpacked size and hash
        as npm (or nodejs.org) says, and whether the mirror has it in the same size
    python scripts/check_agent_releases.py codex 2.18.0 0.180.0
    python scripts/check_agent_releases.py claude-code 0.120.0 2.1.360 --with @agentclientprotocol/sdk=2.16.0 ...
    python scripts/check_agent_releases.py opencode 2.7.0
        the packages of other versions, to be put into the table
    python scripts/check_agent_releases.py --node 24.25.0
        the same for Node

Of a kind with an adapter the packages that are the same everywhere are
fetched as well (a few MB, to the system's temporary directory) and their
code is read, not run: which packages the adapter's program can reach. One
that is not among those named, or one that is named and never reached, ends
it without a table. That needs ``node`` on the PATH.

Only the small files are fetched; whether the large ones arrive and start is
``tests/unit/nekopower/test_acp_install_real.py``. The table is read as a
file, without importing the application. Uses the standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "nekopower" / "acp" / "releases.py"
REACHES = Path(__file__).with_name("agent_package_reach.cjs")
TIMEOUT = 30.0


def read_table() -> ModuleType:
    """Return the table as a module of its own: it imports nothing of the application."""
    spec = importlib.util.spec_from_file_location("agent_releases", TABLE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def ask(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "agent-release-check"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
        return answer.read()


def size_of(url: str) -> int:
    """Return how large a file is, from how the answer to a request for its first byte begins: a host may send all of it instead."""
    request = urllib.request.Request(url, headers={"User-Agent": "agent-release-check", "Range": "bytes=0-0"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
        if answer.status == 206:
            return int(answer.headers["Content-Range"].rpartition("/")[2])
        if answer.headers.get("Content-Length") is not None:
            return int(answer.headers["Content-Length"])
        return sum(len(piece) for piece in iter(lambda: answer.read(1 << 20), b""))


def published(table: ModuleType, name: str, version: str) -> Any:
    """Return a package as npm publishes it."""
    said = json.loads(ask(f"{table.NPM_HOSTS[0]}/{name.replace('/', '%2f')}/{version}"))["dist"]
    integrity = next(item for item in said["integrity"].split() if item.startswith("sha512-"))
    unsized = table.Package(name, version, size=0, unpacked=said["unpackedSize"], integrity=integrity)
    return table.Package(name, version, size=size_of(f"{table.NPM_HOSTS[0]}/{unsized.path}"), unpacked=unsized.unpacked, integrity=integrity)


def together(work: Any, items: Any) -> list[Any]:
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(work, items))


def reach(table: ModuleType, script: str, packages: list[Any]) -> set[str]:
    """Return the packages the program of an adapter can reach; ends the run where its code leaves that open."""
    node = shutil.which("node")
    if node is None:
        raise SystemExit("node is not on the PATH: which packages the adapter reaches cannot be told")
    with tempfile.TemporaryDirectory(prefix="agent-reach-") as directory:
        modules = Path(directory) / "node_modules"
        for package in packages:
            data = ask(f"{table.NPM_HOSTS[0]}/{package.path}")
            if len(data) != package.size or hashlib.sha512(data).hexdigest() != package.digest:
                raise SystemExit(f"{package.name} {package.version} is not what npm says it is")
            archive = Path(directory) / "package.tgz"
            archive.write_bytes(data)
            unpack(archive, modules / package.name)
        name = "/".join(script.split("/")[: 2 if script.startswith("@") else 1])
        done = subprocess.run(
            [node, "--expose-internals", str(REACHES), str(modules), name], capture_output=True, text=True, encoding="utf-8", check=False,
        )
    if done.returncode:
        raise SystemExit(done.stderr or done.stdout)
    told = json.loads(done.stdout)
    if told["missing"] or told["unclear"] or told["unread"]:
        raise SystemExit("what the adapter reaches is not among the packages named:\n" + json.dumps(told, indent=1, ensure_ascii=False)[:4000])
    return set(told["packages"])


def unpack(archive: Path, target: Path) -> None:
    root = target.resolve()
    with tarfile.open(archive, "r:gz") as bundle:
        for member in bundle:
            inner = PurePosixPath(member.name).parts[1:]
            path = root.joinpath(*inner).resolve()
            if not member.isfile() or not inner or not path.is_relative_to(root):
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            source = bundle.extractfile(member)
            assert source is not None
            path.write_bytes(source.read())


def written(package: Any, indent: str) -> str:
    return (
        f'{indent}Package(\n{indent}    "{package.name}", "{package.version}", size={package.size:_}, unpacked={package.unpacked:_},\n'
        f'{indent}    integrity="{package.integrity}",\n{indent})'
    )


def compare(table: ModuleType) -> int:
    """Compare every file of the table with what is published; returns how many differ."""
    packages = {
        (package.name, package.version): package
        for release in table.RELEASES.values() for tag in release.platforms for package in release.packages(tag)
    }
    wrong: list[str] = []

    def look(package: Any) -> str:
        try:
            now = published(table, package.name, package.version)
            mirror = size_of(f"{table.NPM_HOSTS[1]}/{package.path}")
        except (OSError, KeyError, ValueError) as exc:
            wrong.append(package.name)
            return f"?? {package.name} {package.version}: {exc}"
        if now != package or mirror != package.size:
            wrong.append(package.name)
            return f"!! {package.name} {package.version}: npm has {now}, the mirror {mirror} bytes"
        return f"ok {package.name} {package.version} ({package.size / 1e6:.1f} MB)"

    def look_at_node(item: tuple[str, Any]) -> str:
        _tag, build = item
        sums = node_sums(table, table.NODE_VERSION)
        sizes = {size_of(f"{host}/v{table.NODE_VERSION}/{build.file}") for host in table.NODE_HOSTS}
        if sums.get(build.file) != build.sha256 or sizes != {build.size}:
            wrong.append(build.file)
            return f"!! {build.file}: {sums.get(build.file)}, {sizes}"
        return f"ok {build.file} ({build.size / 1e6:.1f} MB)"

    print("\n".join([*together(look, packages.values()), *together(look_at_node, table.NODE_BUILDS.items())]))
    for kind, release in table.RELEASES.items():
        if release.script:
            reached = reach(table, release.script, list(release.common))
            if reached != {package.name for package in release.common}:
                wrong.append(kind)
            print(f"{kind}: its adapter reaches {', '.join(sorted(reached))}")
    return len(wrong)


def node_sums(table: ModuleType, version: str) -> dict[str, str]:
    lines = ask(f"{table.NODE_HOSTS[0]}/v{version}/SHASUMS256.txt").decode().splitlines()
    return {name: digest for digest, name in (line.split() for line in lines)}


def print_node(table: ModuleType, version: str) -> None:
    sums = node_sums(table, version)
    print(f'NODE_VERSION = "{version}"')
    for tag, build in table.NODE_BUILDS.items():
        name = build.file.replace(table.NODE_VERSION, version)
        print(f'    "{tag}": NodeBuild(\n        "{name}", size={size_of(f"{table.NODE_HOSTS[0]}/v{version}/{name}"):_}, unpacked={build.unpacked:_},')
        print(f'        sha256="{sums[name]}",\n    ),')


def print_release(table: ModuleType, kind: str, version: str, engine: str, others: dict[str, str]) -> None:
    release = table.RELEASES.get(kind)
    if release is None or bool(engine) != bool(release.engine):
        raise SystemExit(f"{kind}: {'the version of its program is needed as well' if release else 'not in the table'}")
    first = release.script and "/".join(release.script.split("/")[:2])
    named = {package.name: version if package.name == first else others.get(package.name, package.version) for package in release.common}
    common = together(lambda item: published(table, *item), [*named.items(), *((name, at) for name, at in others.items() if name not in named)])
    if release.script:
        reached = reach(table, release.script, common)
        if idle := {package.name for package in common} - reached:
            raise SystemExit(f"never reached, and not to be fetched: {', '.join(sorted(idle))}")
    of = release.engine or release.version
    platforms = together(
        lambda item: (item[0], published(table, item[1][0].name, item[1][0].version.replace(of, engine or version)), item[1][1]),
        release.platforms.items(),
    )
    print(f'        version="{version}",' + (f'\n        engine="{engine}",' if engine else ""))
    if common:
        print("        common=(\n" + ",\n".join(written(package, " " * 12) for package in common) + ",\n        ),")
    print("        platforms={")
    for tag, package, inside in platforms:
        print(f'            "{tag}": ({written(package, " " * 12).lstrip()}, "{inside}"),')
    print("        },")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kind", nargs="?")
    parser.add_argument("version", nargs="?")
    parser.add_argument("engine", nargs="?", default="", help="of a kind with an adapter: the version of the program it drives")
    parser.add_argument("--with", dest="others", nargs="*", default=[], metavar="PACKAGE=VERSION", help="other packages of the adapter")
    parser.add_argument("--node", help="a version of Node")
    given = parser.parse_args()
    for version in filter(None, (given.version, given.engine, given.node)):
        if not re.fullmatch(r"\d+\.\d+\.\d+", version):
            parser.error(f"{version} is no version")
    table = read_table()
    try:
        if given.node:
            print_node(table, given.node)
        elif given.kind:
            if not given.version:
                parser.error("which version?")
            print_release(table, given.kind, given.version, given.engine, dict(item.rsplit("=", 1) for item in given.others))
        else:
            return 1 if compare(table) else 0
    except urllib.error.URLError as exc:
        raise SystemExit(f"not published, or not to be reached: {exc}") from exc
    return 0


if __name__ == "__main__":
    # What a registry says is printed whatever the console can show.
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    raise SystemExit(main())
