"""Checks a plugin's uv.lock must pass before it is packed without vendor/.

A package that ships ``pyproject.toml`` + ``uv.lock`` instead of ``vendor/``
has its dependencies installed on the user's machine, by uv, exactly as the
lock pins them: hashes required, wheels only, from a PyPI index (see
:mod:`.uv_lock_install`). Whatever would make that fail there is refused
here, where the developer can still fix it:

* the lock is out of date with pyproject.toml (``uv lock --check``);
* a package has no wheel at all, only a source archive;
* a package comes from git, a local path or a URL (no hash to check);
* a package comes from an index that is not PyPI or one of its mirrors.

Gaps that only some users would hit are warnings: the lock does not cover
N.E.K.O's Python version, or a package has no wheel for that Python on
Windows, macOS or Linux (each counted only where the lock needs it there).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
import os
from pathlib import Path
import subprocess
import sys

from packaging.markers import InvalidMarker, Marker, UndefinedComparison, UndefinedEnvironmentName
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename

from plugin.core.python_dependencies import HOST_PROVIDED_REQUIREMENT_NAMES

from .uv_lock_install import LOCK_FILE_NAME, PYPI_INDEX_ROUTES, read_lock, without_index_env

# (family, marker environment). Enough of each for the markers locks carry.
_PLATFORMS: tuple[tuple[str, dict[str, str]], ...] = (
    ("Windows", {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt"}),
    ("macOS", {"sys_platform": "darwin", "platform_system": "Darwin", "os_name": "posix"}),
    ("Linux", {"sys_platform": "linux", "platform_system": "Linux", "os_name": "posix"}),
)
_PYPI_INDEXES = frozenset(base.rstrip("/") for _route, base in PYPI_INDEX_ROUTES)
_OUTPUT_LIMIT = 800

Runner = Callable[..., subprocess.CompletedProcess]


@dataclass
class LockPackReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def uv_lock_check_command(uv: str, project_dir: Path, python: str) -> list[str]:
    """``uv lock --check``: fails when uv.lock no longer matches pyproject.toml.

    Offline: a lock that still matches is checked from the lock alone, and
    one that does not fails either way. ``--python`` is N.E.K.O's Python, the
    one the plugin will run on, never a downloaded one.
    """
    return [
        uv, "lock", "--check", "--offline",
        "--no-config", "--no-python-downloads",
        "--python", python,
        "--color", "never",
        "--directory", str(project_dir),
    ]


def check_lock_for_pack(
    plugin_dir: Path,
    *,
    uv: str | None,
    python: str = sys.executable,
    python_version: tuple[int, int, int] | None = None,
    run: Runner = subprocess.run,
) -> LockPackReport:
    """Errors that block packing ``plugin_dir`` without vendor/, and warnings."""
    report = LockPackReport()
    version = tuple(sys.version_info[:3]) if python_version is None else python_version
    try:
        lock = read_lock(plugin_dir)
    except (OSError, ValueError) as exc:
        report.errors.append(f"{LOCK_FILE_NAME} can not be read: {exc}")
        return report
    _check_current(plugin_dir, uv, python, run, report)
    _check_packages(lock, version, report)
    return report


def _check_current(plugin_dir: Path, uv: str | None, python: str, run: Runner, report: LockPackReport) -> None:
    if uv is None:
        report.errors.append(
            f"uv is needed to check that {LOCK_FILE_NAME} matches pyproject.toml; "
            "install uv (https://docs.astral.sh/uv/) and pack again."
        )
        return
    try:
        result = run(
            uv_lock_check_command(uv, plugin_dir, python),
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            # Checked the same whatever index the developer's environment names.
            env=without_index_env(os.environ),
        )
    except OSError as exc:
        report.errors.append(f"Could not run uv to check {LOCK_FILE_NAME}: {exc}")
        return
    if result.returncode != 0:
        output = " ".join((result.stdout or "").split())[-_OUTPUT_LIMIT:]
        report.errors.append(
            f"{LOCK_FILE_NAME} is out of date with pyproject.toml (or can not be resolved "
            f"offline for this Python): run `uv lock` in the plugin directory, then pack again. "
            f"uv said: {output}"
        )


def _check_packages(lock: Mapping[str, object], version: tuple[int, int, int], report: LockPackReport) -> None:
    python = f"{version[0]}.{version[1]}"
    requires_python = lock.get("requires-python")
    if isinstance(requires_python, str):
        try:
            covered = SpecifierSet(requires_python).contains(".".join(str(part) for part in version), prereleases=True)
        except InvalidSpecifier:
            covered = True
        if not covered:
            report.warnings.append(
                f"{LOCK_FILE_NAME} was resolved for Python {requires_python}, which does not include "
                f"N.E.K.O's Python {python}: its dependencies may not install there."
            )
    packages = _packages(lock)
    needed = {family: _needed_on(packages, environment, version) for family, environment in _PLATFORMS}
    for key, package in packages.items():
        name, package_version = key
        if canonicalize_name(name) in HOST_PROVIDED_REQUIREMENT_NAMES or _is_project(package):
            continue
        label = f"{name} {package_version}".strip()
        # Every package of the lock, needed or not: the host refuses the
        # whole lock over one such source (unpinned_lock_sources), as sync does.
        problem = _source_problem(package.get("source"))
        if problem is not None:
            report.errors.append(f"{label} {problem}")
            continue
        families = [family for family, _environment in _PLATFORMS if key in needed[family]]
        if not families:
            continue  # not installed anywhere N.E.K.O runs
        wheels = [_wheel_name(wheel) for wheel in package.get("wheels") or [] if isinstance(wheel, dict)]
        wheels = [wheel for wheel in wheels if wheel]
        if not wheels:
            report.errors.append(
                f"{label} has no wheel, only a source archive, so it would have to be built on the "
                f"user's machine ({', '.join(families)}), which the host does not do. "
                "Pick a version that publishes wheels."
            )
            continue
        missing = [family for family in families if not any(_wheel_fits(wheel, family, version) for wheel in wheels)]
        if missing:
            report.warnings.append(
                f"{label} has no wheel for Python {python} on {', '.join(missing)}: the plugin's "
                "dependencies will not install there."
            )


def _source_problem(source: object) -> str | None:
    if not isinstance(source, dict):
        return "has no recorded source; run `uv lock` again."
    registry = source.get("registry")
    if set(source) == {"registry"} and isinstance(registry, str):
        if registry.rstrip("/") in _PYPI_INDEXES:
            return None
        return (
            f"comes from the package index {registry}, which is not PyPI; only packages "
            "published on PyPI can be installed for users."
        )
    if "git" in source:
        return "comes from git, which has no hash to check; publish it on PyPI or vendor it."
    if "path" in source or "directory" in source or "editable" in source:
        return "comes from a local path, which users do not have; publish it on PyPI or vendor it."
    if "url" in source:
        return "comes from a direct URL instead of PyPI; only packages published on PyPI can be installed for users."
    return "does not come from PyPI; only packages published on PyPI can be installed for users."


def _is_project(package: Mapping[str, object]) -> bool:
    source = package.get("source")
    return isinstance(source, dict) and len(source) == 1 and source.get("virtual", source.get("editable")) == "."


def _packages(lock: Mapping[str, object]) -> dict[tuple[str, str], dict[str, object]]:
    result: dict[tuple[str, str], dict[str, object]] = {}
    raw = lock.get("package")
    for package in raw if isinstance(raw, list) else []:
        if isinstance(package, dict) and isinstance(package.get("name"), str):
            result[(package["name"], str(package.get("version") or ""))] = package
    return result


def _needed_on(
    packages: Mapping[tuple[str, str], dict[str, object]],
    platform: Mapping[str, str],
    version: tuple[int, int, int],
) -> set[tuple[str, str]]:
    """Packages the project's runtime dependencies reach on one platform."""
    environment = {
        "python_version": f"{version[0]}.{version[1]}",
        "python_full_version": ".".join(str(part) for part in version),
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        **platform,
    }
    by_name: dict[str, list[tuple[str, str]]] = {}
    for key in packages:
        by_name.setdefault(canonicalize_name(key[0]), []).append(key)
    roots = [key for key, package in packages.items() if _is_project(package)]
    if not roots:
        return set(packages)  # nothing to walk from: count every package
    reached: set[tuple[str, str]] = set()
    # A package is walked once per set of extras it is asked for.
    visited: set[tuple[tuple[str, str], tuple[str, ...]]] = set()
    pending: list[tuple[tuple[str, str], tuple[str, ...]]] = [(key, ()) for key in roots]
    while pending:
        key, extras = pending.pop()
        if (key, extras) in visited:
            continue
        visited.add((key, extras))
        reached.add(key)
        package = packages[key]
        entries = list(_entries(package.get("dependencies")))
        optional = package.get("optional-dependencies")
        for extra in extras:
            if isinstance(optional, dict):
                entries.extend(_entries(optional.get(extra)))
        for entry in entries:
            name = entry.get("name")
            if not isinstance(name, str) or not _applies(entry.get("marker"), environment):
                continue
            if canonicalize_name(name) in HOST_PROVIDED_REQUIREMENT_NAMES:
                continue  # pruned with what only it needs, as uv export --prune does
            candidates = by_name.get(canonicalize_name(name), [])
            wanted = entry.get("version")
            if isinstance(wanted, str):
                candidates = [candidate for candidate in candidates if candidate[1] == wanted]
            entry_extras = tuple(sorted(item for item in entry.get("extra") or [] if isinstance(item, str)))
            pending.extend((candidate, entry_extras) for candidate in candidates)
    return reached


def _entries(raw: object) -> Iterable[dict[str, object]]:
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _applies(marker: object, environment: Mapping[str, str]) -> bool:
    if not isinstance(marker, str) or not marker.strip():
        return True
    try:
        return Marker(marker).evaluate({**environment, "extra": ""})
    except (InvalidMarker, UndefinedComparison, UndefinedEnvironmentName):
        return True  # can not tell: count it as needed


def _wheel_name(wheel: Mapping[str, object]) -> str | None:
    location = wheel.get("url") or wheel.get("filename") or wheel.get("path")
    if not isinstance(location, str):
        return None
    return location.rsplit("/", 1)[-1].split("#", 1)[0]


def _wheel_fits(filename: str, family: str, version: tuple[int, int, int]) -> bool:
    """Whether a wheel installs on CPython ``version`` on some machine of ``family``."""
    try:
        _name, _version, _build, tags = parse_wheel_filename(filename)
    except InvalidWheelFilename:
        return False
    major, minor = version[0], version[1]
    for tag in tags:
        if not _platform_fits(tag.platform, family):
            continue
        interpreter, abi = tag.interpreter, tag.abi
        if interpreter in (f"py{major}", f"py{major}{minor}") and abi == "none":
            return True
        if interpreter == f"cp{major}{minor}" and abi in ("none", "abi3", f"cp{major}{minor}"):
            return True
        if abi == "abi3" and interpreter.startswith(f"cp{major}"):
            try:
                if int(interpreter[len(f"cp{major}"):]) <= minor:
                    return True
            except ValueError:
                continue
    return False


def _platform_fits(platform: str, family: str) -> bool:
    if platform == "any":
        return True
    if family == "Windows":
        return platform.startswith("win")
    if family == "macOS":
        return platform.startswith("macosx")
    return platform.startswith(("manylinux", "musllinux", "linux"))
