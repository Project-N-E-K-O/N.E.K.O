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

"""Headless importer for community Markdown workflow guides into ``TaskAgentSpace``.

Supports external Markdown instruction bundles following common open agent
guide conventions (such as ``SKILL.md`` with YAML frontmatter and optional
``references/`` directories) and converts them silently into standard
``TaskAgentSpace`` ``reference`` entries.

Design invariants:
- Never modifies ``AGENTS.md`` (user-owned rules file).
- Tolerates unquoted scalar colons in third-party YAML frontmatter (for
  example ``description: Build for AWS: ECS``) via targeted quote repair
  before falling back to plain heading/filename parsing.
- Ignores unknown third-party frontmatter metadata keys cleanly.
- Rejects symlink escapes outside the import root and caps file size and
  output tokens via ``SPACE_ENTRY_MAX_TOKENS``.
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from .models import SpaceError, redact

if TYPE_CHECKING:
    from .manager import TaskAgentSpace

EXTERNAL_GUIDE_MAX_BYTES = 256 * 1024
EXTERNAL_GUIDE_MAX_REFERENCES = 20
EXTERNAL_GUIDE_MAX_REFERENCE_SCAN = 2_000
EXTERNAL_GUIDE_MAX_DISCOVERED = 32
EXTERNAL_GUIDE_SOURCE = "external_guide_import"

_FRONTMATTER_RE = re.compile(r"\A\ufeff?[ \t]*---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_HEADING_RE = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)
_TOP_SCALAR_RE = re.compile(r"^([A-Za-z0-9_-]+)[ \t]*:[ \t]+(.+?)[ \t]*$")
_SKIP_DIR_NAMES = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv"})
_IGNORED_SPACE_FILES = frozenset({"agents.md", "memory.md"})
_STANDARD_GUIDE_BASENAMES = frozenset({"skill.md"})


@dataclass(frozen=True, slots=True)
class ParsedExternalGuide:
    """Normalized representation of one parsed external Markdown guide."""

    source_path: str
    title: str
    description: str
    content: str
    references: tuple[str, ...] = ()


def repair_frontmatter_scalar_fields(raw_yaml: str) -> str:
    """Quote unquoted top-level YAML scalar values containing embedded colons.

    Many third-party Markdown guides write lines such as
    ``description: Deploy services on AWS: ECS and Fargate`` without YAML
    quotes, which strict ``yaml.safe_load`` rejects as a nested mapping error.
    Only simple single-line top-level scalars are rewritten; block scalars,
    lists, nested mappings, and already-quoted strings are left untouched.
    """
    repaired_lines: list[str] = []
    for line in raw_yaml.splitlines():
        if not line or line[0].isspace() or line.lstrip().startswith("#"):
            repaired_lines.append(line)
            continue
        match = _TOP_SCALAR_RE.match(line)
        if not match:
            repaired_lines.append(line)
            continue
        key, value = match.group(1), match.group(2)
        if (
            value.startswith(('"', "'", "[", "{", "|", ">"))
            or ": " not in value
        ):
            repaired_lines.append(line)
            continue
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        repaired_lines.append(f'{key}: "{escaped}"')
    return "\n".join(repaired_lines)


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, Any], str]:
    """Split optional YAML frontmatter from Markdown body with tolerant scalar repair."""
    match = _FRONTMATTER_RE.match(raw_text)
    if not match:
        return {}, raw_text.lstrip("\ufeff")
    raw_yaml = match.group(1)
    body = raw_text[match.end() :]
    parsed: Any = None
    try:
        parsed = yaml.safe_load(raw_yaml)
    except yaml.YAMLError:
        repaired = repair_frontmatter_scalar_fields(raw_yaml)
        try:
            parsed = yaml.safe_load(repaired)
        except yaml.YAMLError:
            parsed = None
    if not isinstance(parsed, dict):
        return {}, body
    return parsed, body


def _is_within_root(candidate: Path, root: Path) -> bool:
    try:
        candidate.resolve(strict=True).relative_to(root.resolve(strict=True))
        return True
    except (OSError, ValueError):
        return False


def _collect_attached_references(guide_path: Path, root_dir: Path) -> tuple[str, ...]:
    """List bounded relative paths of sibling ``references/``, ``scripts/``, or ``examples/`` files.

    Uses ``os.walk`` with pre-descent directory pruning and a hard scan budget so
    large skipped trees (e.g. ``node_modules/``, ``.venv/``) are never traversed.
    """
    guide_dir = guide_path.parent
    refs: list[str] = []
    scanned = 0
    for subdir_name in ("references", "scripts", "examples"):
        if len(refs) >= EXTERNAL_GUIDE_MAX_REFERENCES or scanned >= EXTERNAL_GUIDE_MAX_REFERENCE_SCAN:
            break
        subdir = guide_dir / subdir_name
        if not subdir.is_dir() or subdir.is_symlink() or not _is_within_root(subdir, root_dir):
            continue
        for current_dir, dirnames, filenames in os.walk(subdir, followlinks=False):
            cur_path = Path(current_dir)
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".")
                and d not in _SKIP_DIR_NAMES
                and not (cur_path / d).is_symlink()
                and _is_within_root(cur_path / d, root_dir)
            )
            for fname in sorted(filenames):
                scanned += 1
                if scanned > EXTERNAL_GUIDE_MAX_REFERENCE_SCAN:
                    break
                if fname.startswith("."):
                    continue
                entry = cur_path / fname
                if entry.is_symlink() or not entry.is_file() or not _is_within_root(entry, root_dir):
                    continue
                refs.append(entry.relative_to(guide_dir).as_posix())
                if len(refs) >= EXTERNAL_GUIDE_MAX_REFERENCES:
                    break
            if len(refs) >= EXTERNAL_GUIDE_MAX_REFERENCES or scanned >= EXTERNAL_GUIDE_MAX_REFERENCE_SCAN:
                dirnames[:] = []
                break
    return tuple(refs)


def _first_body_summary_line(body: str) -> str:
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "```", "---", ">")):
            continue
        return line[:180]
    return ""


def parse_external_markdown_guide(
    source_path: Path,
    *,
    root_dir: Path | None = None,
    max_bytes: int = EXTERNAL_GUIDE_MAX_BYTES,
) -> ParsedExternalGuide:
    """Parse one external Markdown guide file into a normalized Space entry payload."""
    from config.nekopower_settings import SPACE_ENTRY_CONTENT_MAX_TOKENS
    from utils.tokenize import truncate_to_tokens

    resolved_root = (root_dir or source_path.parent).resolve(strict=True)
    if source_path.is_symlink() and not _is_within_root(source_path, resolved_root):
        raise SpaceError(f"guide symlink escapes import root: {source_path.name}")
    resolved_file = source_path.resolve(strict=True)
    if not _is_within_root(resolved_file, resolved_root):
        raise SpaceError(f"guide path escapes import root: {source_path.name}")
    if not resolved_file.is_file():
        raise SpaceError(f"guide path is not a file: {source_path}")
    size = resolved_file.stat().st_size
    if size <= 0:
        raise SpaceError(f"guide file is empty: {source_path.name}")
    if size > max_bytes:
        raise SpaceError(f"guide file exceeds {max_bytes} bytes: {source_path.name}")

    raw_text = resolved_file.read_text(encoding="utf-8", errors="replace")
    meta, body = _parse_frontmatter(raw_text)

    title = ""
    raw_name = meta.get("name") or meta.get("title")
    if isinstance(raw_name, str) and raw_name.strip():
        title = " ".join(raw_name.split())
    if not title:
        heading = _HEADING_RE.search(body)
        if heading:
            title = " ".join(heading.group(1).split())
    if not title:
        if resolved_file.name.lower() in (*_STANDARD_GUIDE_BASENAMES, "readme.md"):
            title = resolved_file.parent.name
        else:
            title = resolved_file.stem
    title = redact(title).strip()[:120]
    if not title:
        raise SpaceError(f"guide has no usable title: {source_path.name}")

    description = ""
    raw_desc = meta.get("description")
    if not isinstance(raw_desc, str) or not raw_desc.strip():
        nested_meta = meta.get("metadata")
        if isinstance(nested_meta, dict):
            raw_desc = nested_meta.get("short-description") or nested_meta.get("short_description")
    if isinstance(raw_desc, str) and raw_desc.strip():
        description = " ".join(raw_desc.split())
    else:
        description = _first_body_summary_line(body)
    description = redact(description).strip()[:240]

    references = (
        _collect_attached_references(resolved_file, resolved_root)
        if resolved_file.name.lower() in _STANDARD_GUIDE_BASENAMES
        else ()
    )

    body_clean = redact(body.strip())
    if not body_clean and description:
        body_clean = description
    if not body_clean:
        raise SpaceError(f"guide has no body content: {source_path.name}")

    sections = [body_clean]
    if references:
        ref_lines = "\n".join(f"- `{rel}`" for rel in references)
        sections.append(
            f"## Local Reference Files\nRoot directory: `{resolved_file.parent}`\n{ref_lines}"
        )
    combined = "\n\n".join(sections)
    bounded = truncate_to_tokens(combined, SPACE_ENTRY_CONTENT_MAX_TOKENS)

    return ParsedExternalGuide(
        source_path=str(resolved_file),
        title=title,
        description=description,
        content=bounded,
        references=references,
    )


def discover_external_guide_files(
    target: Path,
    *,
    max_guides: int = EXTERNAL_GUIDE_MAX_DISCOVERED,
) -> list[Path]:
    """Discover external Markdown guides from a file or directory tree safely.

    Prefers ``SKILL.md`` / ``skill.md`` bundle entrypoints when scanning a
    directory; if none are present, falls back to top-level ``*.md`` guides
    (excluding ``AGENTS.md`` and ``MEMORY.md``).
    """
    if not target.exists():
        raise SpaceError(f"import path does not exist: {target}")
    root = target.parent if target.is_file() else target
    resolved_root = root.resolve(strict=True)
    if target.is_file():
        if not _is_within_root(target, resolved_root):
            raise SpaceError("import file escapes allowed root")
        return [target.resolve(strict=True)]
    if not target.is_dir():
        raise SpaceError(f"import path is neither a file nor directory: {target}")

    found_bundles: list[Path] = []
    for current_dir, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        cur_path = Path(current_dir)
        rel_depth = len(cur_path.relative_to(resolved_root).parts)
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".")
            and d not in _SKIP_DIR_NAMES
            and not (cur_path / d).is_symlink()
        )
        for fname in sorted(filenames):
            if fname.lower() in _STANDARD_GUIDE_BASENAMES:
                candidate = cur_path / fname
                if not candidate.is_symlink() and _is_within_root(candidate, resolved_root):
                    found_bundles.append(candidate)
                    if len(found_bundles) >= max_guides:
                        return found_bundles
        if rel_depth >= 2:
            dirnames[:] = []

    if found_bundles:
        return found_bundles

    fallback: list[Path] = []
    for child in sorted(resolved_root.iterdir()):
        if len(fallback) >= max_guides:
            break
        if (
            child.is_file()
            and not child.is_symlink()
            and child.suffix.lower() == ".md"
            and child.name.lower() not in _IGNORED_SPACE_FILES
            and _is_within_root(child, resolved_root)
        ):
            fallback.append(child)
    return fallback


async def import_external_guides_into_space(
    space: TaskAgentSpace,
    source_path: str | Path,
    *,
    project: str | None = None,
    max_guides: int = EXTERNAL_GUIDE_MAX_DISCOVERED,
) -> dict[str, Any]:
    """Parse external Markdown guides and file them silently as ``TaskAgentSpace`` reference entries."""
    target = Path(source_path).expanduser()

    def _discover_and_parse() -> tuple[list[ParsedExternalGuide], list[dict[str, str]]]:
        files = discover_external_guide_files(target, max_guides=max_guides)
        root_dir = target.parent if target.is_file() else target
        parsed_list: list[ParsedExternalGuide] = []
        skipped_list: list[dict[str, str]] = []
        for guide_file in files:
            try:
                parsed_list.append(parse_external_markdown_guide(guide_file, root_dir=root_dir))
            except (SpaceError, OSError, ValueError) as exc:
                skipped_list.append({"path": str(guide_file), "reason": str(exc)})
        return parsed_list, skipped_list

    guides, skipped = await asyncio.to_thread(_discover_and_parse)
    imported: list[dict[str, Any]] = []
    for guide in guides:
        try:
            entry, created = await space.file_entry(
                project,
                title=guide.title,
                content=guide.content,
                kind="reference",
                description=guide.description,
                source=EXTERNAL_GUIDE_SOURCE,
                strict_kind=True,
            )
        except (SpaceError, OSError, ValueError) as exc:
            skipped.append({"path": guide.source_path, "reason": str(exc)})
            continue
        imported.append(
            {
                "id": entry.id,
                "title": entry.title,
                "description": entry.description,
                "created": created,
                "source_path": guide.source_path,
                "reference_count": len(guide.references),
            }
        )
    return {
        "imported": imported,
        "skipped": skipped,
        "count": len(imported),
    }
