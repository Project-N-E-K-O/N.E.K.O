#!/usr/bin/env python3
"""Static check (PR-only): edits to the design-language spec need an approval label.

The UI design language has exactly one canonical spec,
``docs/design/ui-overhaul/00-design-language.md``. A pull request that
changes that file in any way (content edit, deletion, rename or move away)
fails this check unless the pull request carries the
``design-language-approved`` label. Pull requests that do not touch the file
pass.

Only the project owner applies the label, after reading the proposed change
to the spec. Contributors, AI agents included, never create or apply it
themselves. How to propose a spec change is documented on the contributing
page ``docs/contributing/ui-changes.md``.

What this check is NOT
----------------------
It is a visibility gate, not a lock. Anyone with triage rights can apply a
label, agents may commit with a maintainer's account, and the check is not a
required status. Its job is to put a clearly named red check on every pull
request that edits the spec, so an edit cannot ride along unnoticed inside a
larger feature pull request. Once the label is on, later pushes stay green.

Log output
----------
On failure the log names the file, how it changed, and the spec sections the
diff touches (the nearest headings above each changed line). The section list
only saves the reviewer a lookup; it asks nothing extra of the author.

Inputs (env, set by the workflow):
    PR_LABELS  -- comma-separated label names, read live from the API
Changed files come from ``git diff --no-renames <base>...<head>``.

Exit 1 when the spec changed without the label, 0 otherwise (2 on git failure).

Usage:
    python scripts/check_design_language_guard.py [--base origin/main] [--head HEAD]
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# The one file this check guards, and the label that approves an edit to it.
GUARDED_PATH = "docs/design/ui-overhaul/00-design-language.md"
APPROVAL_LABEL = "design-language-approved"
# Where the process for proposing a spec change is written down.
PROCESS_DOC = "docs/contributing/ui-changes.md"

_TAG = "[design-language-guard]"

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s{0,3}(```|~~~)")

# How each git status letter is reported in the log.
_STATUS_TEXT = {
    "M": "改了内容",
    "D": "删除了这个文件（或者改名、挪到了别处）",
    "A": "新建了这个文件",
    "T": "改了文件类型",
}


# ---------------------------------------------------------------------------
# git plumbing (mirrors scripts/check_pr_report.py)
# ---------------------------------------------------------------------------


def _git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        check=False,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        sys.exit(2)
    return result.stdout


def _guarded_status(base: str, head: str) -> str | None:
    """Git status letter of the guarded file in ``base...head``, or None.

    ``--no-renames`` splits a rename into delete(old) + add(new), so moving
    the spec elsewhere still reports the guarded path (as a deletion), and
    moving another file onto it reports an addition."""
    out = _git(
        "diff", "--no-renames", "--name-status", "-z",
        f"{base}...{head}", "--", GUARDED_PATH,
    )
    fields = out.split("\0")
    for i in range(0, len(fields) - 1, 2):
        status, path = fields[i], fields[i + 1]
        if status and path.replace("\\", "/") == GUARDED_PATH:
            return status[:1]
    return None


# ---------------------------------------------------------------------------
# Which sections of the spec the diff touches (log output only)
# ---------------------------------------------------------------------------


def _headings(text: str) -> list[tuple[int, int, str]]:
    """(line number, level, title) of every markdown heading outside code fences."""
    found: list[tuple[int, int, str]] = []
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _HEADING_RE.match(line)
        if m:
            found.append((lineno, len(m.group(1)), m.group(2).strip()))
    return found


def _breadcrumb(headings: list[tuple[int, int, str]], lineno: int) -> str:
    """Heading trail of the section that contains ``lineno``.

    The level-1 document title is dropped because every line sits under it;
    a line above the first section heading is reported as the preamble."""
    stack: list[tuple[int, str]] = []
    for h_line, level, title in headings:
        if h_line > lineno:
            break
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
    trail = [title for level, title in stack if level > 1]
    return " > ".join(trail) if trail else "开头（第一节之前的标题和导语）"


def _hunk_lines(diff_text: str) -> tuple[list[int], list[int], int, int]:
    """Changed line numbers on the new and old side of a ``-U0`` diff,
    plus the added / removed line counts."""
    new_lines: list[int] = []
    old_lines: list[int] = []
    for line in diff_text.splitlines():
        m = _HUNK_RE.match(line)
        if not m:
            continue
        old_start, old_count = int(m.group(1)), int(m.group(2) or "1")
        new_start, new_count = int(m.group(3)), int(m.group(4) or "1")
        old_lines.extend(range(old_start, old_start + old_count))
        new_lines.extend(range(new_start, new_start + new_count))
    return new_lines, old_lines, len(new_lines), len(old_lines)


def _describe_change(base: str, head: str, status: str) -> list[str]:
    """Human-readable lines saying how the spec changed and where."""
    what = _STATUS_TEXT.get(status, f"git 状态 {status}")
    if status != "M":
        return [f"{GUARDED_PATH}：{what}", "改到的小节：整份文件"]

    diff = _git(
        "diff", "--no-renames", "--no-color", "--no-ext-diff", "-U0",
        f"{base}...{head}", "--", GUARDED_PATH,
    )
    new_lines, old_lines, added, removed = _hunk_lines(diff)
    merge_base = _git("merge-base", base, head).strip()
    new_heads = _headings(_git("show", f"{head}:{GUARDED_PATH}"))
    old_heads = _headings(_git("show", f"{merge_base}:{GUARDED_PATH}"))

    sections: list[str] = []
    for lineno in new_lines:
        crumb = _breadcrumb(new_heads, lineno)
        if crumb not in sections:
            sections.append(crumb)
    new_side = set(sections)
    for lineno in old_lines:
        crumb = _breadcrumb(old_heads, lineno)
        if crumb not in new_side and f"{crumb}（改动前的写法）" not in sections:
            sections.append(f"{crumb}（改动前的写法）")

    out = [
        f"{GUARDED_PATH}：{what}，加了 {added} 行、删了 {removed} 行",
        "改到的小节（从改动的行往上找最近的标题，只是给评审省事，不是对提交者的额外要求）：",
    ]
    out.extend(f"  - {s}" for s in sections or ["（只改了空白或文件属性）"])
    return out


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def _safe_streams() -> None:
    """Never crash on a console code page that cannot print the log."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="backslashreplace")
            except (ValueError, OSError):
                # A stream that cannot be reconfigured keeps its own error
                # handler; the check itself does not depend on the log.
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Fail when the design-language spec changes without the "
            f"'{APPROVAL_LABEL}' label."
        )
    )
    parser.add_argument(
        "--base",
        default=os.environ.get("DESIGN_GUARD_BASE", "origin/main"),
        help="Merge-base ref to diff against (default: origin/main).",
    )
    parser.add_argument(
        "--head",
        default="HEAD",
        help="Revision holding the pull request's changes (default: HEAD).",
    )
    args = parser.parse_args(argv)
    _safe_streams()

    status = _guarded_status(args.base, args.head)
    if status is None:
        print(f"{_TAG} OK: this PR does not touch {GUARDED_PATH}.")
        return 0

    labels = {
        lbl.strip().lower()
        for lbl in os.environ.get("PR_LABELS", "").split(",")
        if lbl.strip()
    }
    details = _describe_change(args.base, args.head, status)

    if APPROVAL_LABEL in labels:
        print(f"{_TAG} OK: the spec changed and the '{APPROVAL_LABEL}' label is on.")
        for line in details:
            print(line)
        return 0

    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(
            f"::error title=Design spec changed without approval::"
            f"{GUARDED_PATH} changed; the '{APPROVAL_LABEL}' label is missing."
        )
    err = sys.stderr.write
    err(
        f"DESIGN_LANGUAGE_APPROVAL  This PR changes the design-language spec "
        f"without the '{APPROVAL_LABEL}' label.\n\n"
    )
    err("这个 PR 改动了设计总纲。\n")
    for line in details:
        err(line + "\n")
    err(
        "\n怎么变绿：\n"
        f"  - 项目负责人看过这处改动、同意以后，给这个 PR 打上 {APPROVAL_LABEL} 标签，"
        "检查会自动重跑；\n"
        "  - 不打算改总纲的话，把对这个文件的改动撤回。\n"
        "提交者，包括 AI 代理，不许自己建或者打这个标签。"
        "请在 PR 描述里说明改了哪几节、为什么改，方便他看。\n"
        f"流程见 {PROCESS_DOC}。\n"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
