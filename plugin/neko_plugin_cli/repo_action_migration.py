"""Safely add standard Market GitHub Actions files to a plugin repository."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .repo_state import git_output
from .templates.generator import (
    MARKET_ACTIONS_NEKO_REF,
    MARKET_ACTIONS_NEKO_REPOSITORY,
    MARKET_ACTIONS_MANAGED_HEADER,
    PluginSpec,
    render_release_workflow,
    render_ruff_config,
    render_verify_workflow,
)

RELEASE_WORKFLOW_PATH = Path(".github/workflows/release.yml")

# Exact normalized fingerprints of the inline workflows emitted at PR base
# d5f4b36, the first thin callers emitted at a250623, and the managed verify
# and release callers emitted before they requested attestation permissions.
# Dynamic values are normalized by _is_known_legacy_template before hashing.
_LEGACY_TEMPLATE_FINGERPRINTS = {
    Path(".github/workflows/verify.yml"): frozenset(
        {
            "fef67dc6fcc51cdab28c7a2b6ddd7534792b4b1f5cdf00918608b4476d758164",
            "d564c7e4f5a8ebbc3477c342321f5b1d6a218821f04bd57312a9b9d73a35112f",
            "afed72bcadd91a1a1037c6181481688d4c0f04467257c2cf422e696b97617e58",
        }
    ),
    Path(".github/workflows/release.yml"): frozenset(
        {
            "620a86589cca4bca0be0ea04cb8dc276a5debd0f1dbc1013984c8c496cf6bec7",
            "5669fe1c13e944bc4e0ba20d0a3dc47626e68e80aa310ff1fae3973596b68e0c",
            "b99cd95664a8df9a8c3708e343dcd322083df61e7b1a4a4668b779f4d23eea2a",
        }
    ),
    Path("ruff.toml"): frozenset(
        {
            # The ruff.toml body emitted before the Market CI import-sorting settings.
            "d759a821ccce9e33711c5c6011519a3d546fdcf8c796b67466fb316233c20119",
        }
    ),
}
# Earlier managed contents, header included, that still count as current, so
# repositories generated with them are left as they are. The ruff.toml from
# before the import-sorting settings (``src = []``, ``detect-same-package``)
# differs only in how the plugin's own modules and ``plugin.*`` sort.
_PREVIOUS_CURRENT_FINGERPRINTS = {
    Path("ruff.toml"): frozenset(
        {
            "b4303b147c481bc7ec6e96a0a68e7fb3c71d653fe1277c40ad48b4bac8b55efe",
        }
    ),
}


class ActionFileStatus(StrEnum):
    ADD = "ADD"
    CURRENT = "CURRENT"
    UPGRADE = "UPGRADE"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class ActionFileChange:
    relative_path: Path
    status: ActionFileStatus
    content: str


def migrate_github_actions(
    spec: PluginSpec,
    target_dir: Path,
    *,
    dry_run: bool = False,
) -> list[ActionFileChange]:
    """Plan and apply conflict-free standard GitHub Actions file changes."""
    rendered = {
        Path("ruff.toml"): render_ruff_config(),
        Path(".github/workflows/verify.yml"): render_verify_workflow(spec),
        Path(".github/workflows/release.yml"): render_release_workflow(spec),
    }
    changes: list[ActionFileChange] = []
    for relative_path, default_content in rendered.items():
        path = target_dir / relative_path
        content = default_content
        if path.is_symlink() or _has_conflicting_parent(path, target_dir):
            status = ActionFileStatus.CONFLICT
        elif not path.exists():
            status = ActionFileStatus.ADD
        elif path.is_file():
            try:
                existing = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                status = ActionFileStatus.CONFLICT
            else:
                preserved_dir, preserved_pkg = _extract_preserved_workflow_inputs(
                    relative_path, existing, spec
                )
                if preserved_dir or preserved_pkg:
                    if relative_path == Path(".github/workflows/verify.yml"):
                        content = render_verify_workflow(
                            spec,
                            plugin_directory=preserved_dir,
                            package_name=preserved_pkg,
                        )
                    elif relative_path == Path(".github/workflows/release.yml"):
                        content = render_release_workflow(
                            spec,
                            plugin_directory=preserved_dir,
                            package_name=preserved_pkg,
                        )
                if existing == content:
                    status = ActionFileStatus.CURRENT
                elif existing == content.removeprefix(MARKET_ACTIONS_MANAGED_HEADER):
                    status = ActionFileStatus.UPGRADE
                elif _fingerprint(existing) in _PREVIOUS_CURRENT_FINGERPRINTS.get(
                    relative_path, frozenset()
                ):
                    status = ActionFileStatus.CURRENT
                elif _is_known_legacy_template(
                    relative_path,
                    existing,
                    spec,
                    strip_preserved_inputs=bool(preserved_dir or preserved_pkg),
                ):
                    status = ActionFileStatus.UPGRADE
                else:
                    status = ActionFileStatus.CONFLICT
        else:
            status = ActionFileStatus.CONFLICT
        changes.append(ActionFileChange(relative_path, status, content))

    if dry_run or any(
        change.status is ActionFileStatus.CONFLICT for change in changes
    ):
        return changes

    for change in changes:
        if change.status not in {ActionFileStatus.ADD, ActionFileStatus.UPGRADE}:
            continue
        path = target_dir / change.relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(change.content, encoding="utf-8", newline="\n")
    return changes


_PACKAGE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\.neko-plugin")
# The key, bare or quoted, not a value that merely contains the word.
_PACKAGE_NAME_KEY_RE = re.compile(r"""(?:^|[{,])\s*["']?package-name["']?\s*:""")
_YAML_SPECIAL_PREFIXES = ("&", "*", "!", "[", "]", "{", "}", ",", "|", ">", "%", "@", "`", "'", '"')


def _is_safe_plain_plugin_directory(value: str) -> bool:
    if (
        not value
        or len(value) > 500
        or value.startswith("/")
        or value.startswith(_YAML_SPECIAL_PREFIXES)
        or (value.startswith("-") and (len(value) == 1 or value[1].isspace()))
        or " #" in value
        or any(c in value for c in "\\:%?#")
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        return False
    return True


def _extract_preserved_workflow_inputs(
    relative_path: Path,
    content: str,
    spec: PluginSpec,
) -> tuple[str, str]:
    """Extract optional ``plugin-directory`` / ``package-name`` right after ``plugin-id``."""
    if relative_path not in {
        Path(".github/workflows/verify.yml"),
        Path(".github/workflows/release.yml"),
    }:
        return "", ""
    anchor = f"      plugin-id: {spec.plugin_id}"
    lines = content.splitlines()
    matches = [idx for idx, line in enumerate(lines) if line == anchor]
    if len(matches) != 1:
        return "", ""
    plugin_directory = ""
    package_name = ""
    seen_dir = False
    seen_pkg = False
    for line in lines[matches[0] + 1 :]:
        if line.startswith("      plugin-directory: "):
            if seen_dir:
                return "", ""
            val = line.removeprefix("      plugin-directory: ").strip()
            if not _is_safe_plain_plugin_directory(val):
                return "", ""
            plugin_directory = val
            seen_dir = True
        elif line.startswith("      package-name: "):
            if seen_pkg:
                return "", ""
            val = line.removeprefix("      package-name: ").strip()
            if len(val) > 255 or _PACKAGE_NAME_RE.fullmatch(val) is None:
                return "", ""
            package_name = val
            seen_pkg = True
        else:
            break
    return plugin_directory, package_name


def release_package_name(content: str, plugin_id: str) -> str | None:
    """The file name this ``release.yml`` gives the package in the GitHub Release.

    None when it sets ``package-name`` in a form that setup-repo does not
    write and nothing here resolves, such as an expression or a quoted value.
    """
    _, name = _extract_preserved_workflow_inputs(
        RELEASE_WORKFLOW_PATH, content, PluginSpec(plugin_id=plugin_id)
    )
    if name:
        return name
    if any(_PACKAGE_NAME_KEY_RE.search(line.partition("#")[0]) for line in content.splitlines()):
        return None
    return f"{plugin_id}.neko-plugin"


def read_release_package_name(plugin_dir: Path, plugin_id: str) -> str | None:
    """:func:`release_package_name` of the plugin directory's own ``release.yml``.

    A missing or unreadable file sets no name; :func:`migrate_github_actions`
    reports that file itself.
    """
    try:
        content = (plugin_dir / RELEASE_WORKFLOW_PATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        content = ""
    return release_package_name(content, plugin_id)


def committed_release_package_name(
    plugin_dir: Path, commit: str, plugin_id: str
) -> str | None:
    """:func:`release_package_name` at ``commit``, which is what GitHub builds.

    The working tree or a local tag may say something else. None also when this
    clone has no such commit, as for a Release made from another one.
    """
    content = git_output(plugin_dir, "show", f"{commit}:{RELEASE_WORKFLOW_PATH.as_posix()}")
    return None if content is None else release_package_name(content, plugin_id)


def _strip_preserved_workflow_inputs(content: str, spec: PluginSpec) -> str:
    anchor = f"      plugin-id: {spec.plugin_id}"
    lines = content.splitlines(keepends=True)
    matches = [
        idx for idx, line in enumerate(lines) if line.rstrip("\r\n") == anchor
    ]
    if len(matches) != 1:
        return content
    idx = matches[0]
    end = idx + 1
    while end < len(lines) and (
        lines[end].startswith("      plugin-directory: ")
        or lines[end].startswith("      package-name: ")
    ):
        end += 1
    return "".join([*lines[: idx + 1], *lines[end:]])


def _is_known_legacy_template(
    relative_path: Path,
    content: str,
    spec: PluginSpec,
    *,
    strip_preserved_inputs: bool = False,
) -> bool:
    fingerprints = _LEGACY_TEMPLATE_FINGERPRINTS.get(relative_path)
    if not fingerprints:
        return False
    normalized = content.removeprefix(MARKET_ACTIONS_MANAGED_HEADER)
    if strip_preserved_inputs:
        normalized = _strip_preserved_workflow_inputs(normalized, spec)
    for current, placeholder in (
        (f"  PLUGIN_ID: {spec.plugin_id}", "  PLUGIN_ID: <PLUGIN_ID>"),
        (
            f"  NEKO_REPOSITORY: {MARKET_ACTIONS_NEKO_REPOSITORY}",
            "  NEKO_REPOSITORY: <NEKO_REPOSITORY>",
        ),
        (f"  NEKO_REF: {MARKET_ACTIONS_NEKO_REF}", "  NEKO_REF: <NEKO_REF>"),
        (
            f"    uses: {MARKET_ACTIONS_NEKO_REPOSITORY}/.github/workflows/"
            f"plugin-market-verify.yml@{MARKET_ACTIONS_NEKO_REF}",
            "    uses: <NEKO_REPOSITORY>/.github/workflows/"
            "plugin-market-verify.yml@<NEKO_REF>",
        ),
        (
            f"    uses: {MARKET_ACTIONS_NEKO_REPOSITORY}/.github/workflows/"
            f"plugin-market-release.yml@{MARKET_ACTIONS_NEKO_REF}",
            "    uses: <NEKO_REPOSITORY>/.github/workflows/"
            "plugin-market-release.yml@<NEKO_REF>",
        ),
        (f"      plugin-id: {spec.plugin_id}", "      plugin-id: <PLUGIN_ID>"),
        (
            f"      neko-ref: {MARKET_ACTIONS_NEKO_REF}",
            "      neko-ref: <NEKO_REF>",
        ),
    ):
        normalized = normalized.replace(current, placeholder)
    return _fingerprint(normalized) in fingerprints


def _fingerprint(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _has_conflicting_parent(path: Path, target_dir: Path) -> bool:
    for parent in path.parents:
        if parent == target_dir:
            return False
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            return True
    return True
