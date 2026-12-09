"""GitHub CLI provider for pull-request operations."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import tempfile
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from nekopower.host.pull_requests import PRInfo, PullRequestError, PullRequestReader
from utils.github_pr import ReviewHeadChanged as ReviewHeadChanged
from utils.github_pr import read_review_feedback as read_review_feedback
from utils.github_pr import read_status as read_status

if TYPE_CHECKING:
    from nekopower.host.worktrees import PRRequest


class _GhRunner(Protocol):
    async def __call__(
        self, program: str, cwd: Path, args: list[str], /, *,
        action: str, stdin_bytes: bytes | None = None, timeout: float | None = None,
    ) -> tuple[int, bytes, bytes]: ...


class GitHubPullRequests:
    """Use the locally authenticated GitHub CLI for the host's PR operations."""

    def __init__(self, run: _GhRunner, gh: str = "gh", *, reader: PullRequestReader | None = None) -> None:
        self._run = run
        self._gh = gh
        self._reader = reader

    async def _read(self, args: list[str], *, action: str) -> tuple[int, bytes, bytes]:
        try:
            return await self._run(self._gh, Path(tempfile.gettempdir()), args, action=action, timeout=8.0)
        except PullRequestError:
            return 1, b"", b""

    async def status(self, url: str) -> dict[str, Any] | None:
        if self._reader is not None:
            status = await self._reader.status(url)
            if status is not None and status.get("state") != "unavailable":
                return status
        return await read_status(url, partial(self._read, action="pr view"))

    async def review_feedback(self, url: str, head: str, *, trusted_only: bool = False) -> tuple[str, ...] | None:
        if self._reader is not None:
            feedback = await self._reader.review_feedback(url, head, trusted_only=trusted_only)
            if feedback is not None:
                return feedback
        try:
            async with asyncio.timeout(24.0):
                return await read_review_feedback(
                    url, head, partial(self._read, action="pr review feedback"), trusted_only=trusted_only,
                )
        except TimeoutError:
            return None

    def _failed(self, action: str, output: bytes) -> PullRequestError:
        return PullRequestError(f"{self._gh} {action}: {output.decode('utf-8', 'replace').strip()[:500]}")

    async def find(self, repository: str, request: PRRequest) -> PRInfo | None:
        args = [
            "pr", "list", "--repo", repository,
            "--head", request.branch,
            "--base", request.base_branch,
            "--state", "open",
            "--json", "url,number,headRefName,baseRefName,isCrossRepository",
            "--limit", "10",
        ]
        returncode, stdout, stderr = await self._run(self._gh, request.repo_root, args, action="pr list")
        if returncode != 0:
            raise self._failed("pr list", stderr or stdout)
        raw = stdout.decode("utf-8", "replace").strip()
        if not raw:
            return None
        try:
            items = json.loads(raw)
        except ValueError as exc:
            # Windows .cmd shims or wrapper scripts may emit text before the JSON array.
            items = None
            offset = 0
            for line in raw.splitlines(keepends=True):
                if line.lstrip().startswith("["):
                    try:
                        items = json.loads(raw[offset:])
                        break
                    except ValueError:
                        pass
                offset += len(line)
            if items is None:
                raise PullRequestError(f"{self._gh} pr list returned invalid JSON: {exc}") from exc
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict) or item.get("isCrossRepository"):
                continue
            if item.get("headRefName", request.branch) != request.branch:
                continue
            if item.get("baseRefName", request.base_branch) != request.base_branch:
                continue
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            raw_number = item.get("number")
            number = raw_number if isinstance(raw_number, int) and not isinstance(raw_number, bool) else None
            return PRInfo(url=url, number=number if number is not None else _pr_number(url))
        return None

    async def create(self, repository: str, request: PRRequest) -> PRInfo:
        args = [
            "pr", "create", "--repo", repository,
            "--head", request.branch,
            "--base", request.base_branch,
            "--title", request.title,
            "--body-file", "-",
        ]
        if request.draft:
            args.append("--draft")
        returncode, stdout, stderr = await self._run(
            self._gh, request.repo_root, args, stdin_bytes=request.body.encode("utf-8"), action="pr create",
        )
        if returncode != 0:
            combined = (stderr + b"\n" + stdout).decode("utf-8", "replace")
            if "already exists" in combined.lower():
                with contextlib.suppress(PullRequestError):
                    recovered = await self.find(repository, request)
                    if recovered is not None:
                        return recovered
            raise self._failed("pr create", stderr or stdout)
        text = stdout.decode("utf-8", "replace").strip()
        url = ""
        for line in reversed(text.splitlines()):
            stripped = line.strip()
            if stripped.startswith(("http://", "https://")):
                url = stripped
                break
        if not url:
            match = re.search(r"https?://\S+", text)
            url = match.group(0) if match else text
        return PRInfo(url=url, number=_pr_number(url))


def _pr_number(url: str) -> int | None:
    match = re.search(r"/pull/(\d+)(?:$|[/?#])", url)
    return int(match.group(1)) if match else None
