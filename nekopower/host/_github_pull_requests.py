"""Host-side GitHub CLI operations for pull requests."""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import SplitResult, urlsplit

if TYPE_CHECKING:
    from pathlib import Path

    from nekopower.host.worktrees import PRInfo, PRRequest


class _GhRunner(Protocol):
    async def __call__(
        self, program: str, cwd: Path, args: list[str], /, *,
        action: str, stdin_bytes: bytes | None = None,
    ) -> tuple[int, bytes, bytes]:
        raise NotImplementedError


_PR_PATH = re.compile(r"/([\w.-]+/[\w.-]+)/pull/([1-9][0-9]{0,14})/?", re.ASCII)
_STATUS_FIELDS = "state,isDraft,reviewDecision,statusCheckRollup,headRefOid,headRefName,baseRefName,isCrossRepository"
_PR_STATES = {"OPEN": "open", "CLOSED": "closed", "MERGED": "merged"}
_REVIEW_STATES = {
    "APPROVED": "approved",
    "CHANGES_REQUESTED": "changesRequested",
    "REVIEW_REQUIRED": "reviewRequired",
}
_PASSED = {"SUCCESS", "NEUTRAL", "SKIPPED"}
_FAILED = {"FAILURE", "ERROR", "ACTION_REQUIRED", "CANCELLED", "STARTUP_FAILURE", "STALE", "TIMED_OUT"}
_PENDING = {"PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS", "REQUESTED", "WAITING"}
_AUTO_REPAIR_FAILURES = {"FAILURE", "ERROR", "STARTUP_FAILURE", "TIMED_OUT"}
_REVIEW_FRAGMENT = re.compile(r"(?:discussion_r|pullrequestreview-)[1-9][0-9]*", re.ASCII)
_PUBLISHED_REVIEW = {"APPROVED", "CHANGES_REQUESTED", "COMMENTED"}
_TRUSTED_REVIEW_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}
_TRUSTED_REVIEW_BOTS = {"coderabbitai", "chatgpt-codex-connector"}
_MAX_FEEDBACK_LINKS = 8
_REVIEW_COMMENT_FIELDS = """
fragment ReviewThreadComments on PullRequestReviewCommentConnection {
  pageInfo { hasPreviousPage startCursor }
  nodes {
    url authorAssociation author { login __typename } replyTo { id }
    pullRequestReview { state submittedAt commit { oid } }
  }
}
"""
_REVIEW_QUERY = """
query($owner: String!, $repo: String!, $number: Int!,
      $reviews: Boolean!, $threads: Boolean!, $reviewBefore: String, $threadBefore: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      state isCrossRepository headRefOid author { login }
      latestOpinionatedReviews(last: 50, before: $reviewBefore) @include(if: $reviews) {
        pageInfo { hasPreviousPage startCursor }
        nodes { state url commit { oid } authorAssociation author { login __typename } }
      }
      reviewThreads(last: 50, before: $threadBefore) @include(if: $threads) {
        pageInfo { hasPreviousPage startCursor }
        nodes { id isResolved isOutdated comments(last: 10) { ...ReviewThreadComments } }
      }
    }
  }
}
""" + _REVIEW_COMMENT_FIELDS
_THREAD_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $thread: ID!, $before: String!) {
  repository(owner: $owner, name: $repo) { pullRequest(number: $number) { state isCrossRepository headRefOid } }
  node(id: $thread) {
    ... on PullRequestReviewThread {
      isResolved isOutdated comments(last: 30, before: $before) { ...ReviewThreadComments }
    }
  }
}
""" + _REVIEW_COMMENT_FIELDS


class ReviewHeadChanged(Exception):
    """Feedback no longer belongs to the open PR head being checked."""


def _check_status(checks: Any, *, failed: set[str] = _FAILED) -> str | None:
    if not isinstance(checks, list) or not checks:
        return None
    states: set[str | None] = set()
    for check in checks:
        if not isinstance(check, dict):
            return None
        if check.get("status") == "COMPLETED":
            result = check.get("conclusion")
        else:
            result = check.get("status") or check.get("state")
        states.add(result if isinstance(result, str) else None)
    if states & failed:
        return "checksFailed"
    if states & _PENDING:
        return "checksPending"
    return "checksPassed" if states <= _PASSED else None


def _parse_pr_url(url: str) -> tuple[SplitResult, str, int] | None:
    if not url.isprintable() or " " in url or "\\" in url:
        return None
    try:
        target = urlsplit(url)
    except ValueError:
        return None
    if target.scheme not in ("http", "https") or not target.hostname or target.username is not None:
        return None
    match = _PR_PATH.fullmatch(target.path)
    if match is None:
        return None
    repo, number = match.groups()
    if any(part in (".", "..") for part in repo.split("/")):
        return None
    return target, repo, int(number)


async def read_status(
    url: str, run: Callable[[list[str]], Awaitable[tuple[int, bytes, bytes]]]
) -> dict[str, Any] | None:
    """Keep the PR link and query GitHub.com through the supplied gh runner."""
    parsed = _parse_pr_url(url)
    if parsed is None:
        return None
    target, repo, number = parsed
    result = {"url": url, "number": number, "state": "unavailable", "checks": None, "review": None}
    if target.scheme != "https" or target.netloc.lower() != "github.com":
        return result
    returncode, stdout, _ = await run([
        "pr", "view", str(number), "--repo", f"github.com/{repo}", "--json", _STATUS_FIELDS,
    ])
    if returncode != 0:
        return result
    try:
        data = json.loads(stdout)
    except ValueError:
        return result
    if not isinstance(data, dict) or data.get("state") not in ("OPEN", "CLOSED", "MERGED"):
        return result
    state = _PR_STATES[data["state"]]
    if state == "open" and data.get("isDraft") is True:
        state = "draft"
    revision = data.get("headRefOid")
    head = (
        {
            "repository": f"github.com/{repo}",
            "branch": data["headRefName"],
            "base_branch": data["baseRefName"],
            "commit": revision,
        }
        if data.get("isCrossRepository") is False
        and isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision)
        and isinstance(data.get("headRefName"), str) and isinstance(data.get("baseRefName"), str)
        else None
    )
    review = data.get("reviewDecision")
    checks = data.get("statusCheckRollup")
    return {
        **result,
        "state": state,
        "checks": _check_status(checks),
        "review": _REVIEW_STATES.get(review) if isinstance(review, str) else None,
        # Interrupted or superseded checks remain visible but do not start an automatic repair.
        **({"auto_repair_checks_failed": True} if _check_status(checks, failed=_AUTO_REPAIR_FAILURES) == "checksFailed" else {}),
        **({"head": head} if head is not None else {}),
    }


def _feedback_link(url: Any, base_url: str) -> str | None:
    if isinstance(url, str):
        page, _, fragment = url.partition("#")
        if page.casefold() == base_url.casefold() and _REVIEW_FRAGMENT.fullmatch(fragment):
            return f"{base_url}#{fragment}"
    return None


def _previous_page(connection: dict[str, Any], seen: set[str]) -> str | None:
    page = connection["pageInfo"]
    if not page["hasPreviousPage"]:
        return None
    cursor = page["startCursor"]
    if not isinstance(cursor, str) or not cursor or cursor in seen:
        raise ValueError("invalid GitHub review cursor")
    seen.add(cursor)
    return cursor


def _trusted_reviewer(feedback: dict[str, Any]) -> bool:
    actor = feedback.get("author") or {}
    if actor.get("__typename") == "Bot":
        login = (actor.get("login") or "").casefold().removesuffix("[bot]")
        return login in _TRUSTED_REVIEW_BOTS
    return actor.get("__typename") == "User" and feedback.get("authorAssociation") in _TRUSTED_REVIEW_ASSOCIATIONS


def _thread_feedback(
    thread: dict[str, Any], head: str, author: str, base_url: str, *, trusted_only: bool,
) -> str | None:
    for comment in reversed(thread["comments"]["nodes"]):
        review = comment["pullRequestReview"]
        if (
            not review or review["state"] not in _PUBLISHED_REVIEW or not review["submittedAt"]
            or (review["commit"] or {}).get("oid") != head
        ):
            continue
        # An author may submit an automated review as themselves. Their reply inside a
        # thread is usually an acknowledgement and must not renew that review.
        login = ((comment["author"] or {}).get("login") or "").casefold()
        if comment["replyTo"] is not None and (not login or login == author):
            continue
        if trusted_only and not _trusted_reviewer(comment):
            continue
        link = _feedback_link(comment["url"], base_url)
        if link is not None:
            return link
    return None


async def read_review_feedback(
    url: str, head: str, run: Callable[[list[str]], Awaitable[tuple[int, bytes, bytes]]], *, trusted_only: bool = False,
) -> tuple[str, ...] | None:
    """Read explicit change requests and unresolved discussions, without review text.

    None means the feedback could not be determined. A confirmed change to the
    open PR head raises ReviewHeadChanged, including when it closes during pagination.
    """
    parsed = _parse_pr_url(url)
    if parsed is None:
        return ()
    target, repo, number = parsed
    if target.scheme != "https" or target.netloc.lower() != "github.com":
        return ()
    owner, name = repo.split("/")
    base_url = f"https://github.com/{repo}/pull/{number}"
    args = [
        "api", "--hostname", "github.com", "graphql", "-f", f"owner={owner}", "-f", f"repo={name}", "-F", f"number={number}",
    ]

    async def load(query: str, fields: list[str]) -> dict[str, Any]:
        returncode, stdout, _ = await run([*args, "-f", f"query={query}", *fields])
        if returncode != 0:
            raise ValueError("GitHub review lookup failed")
        result = json.loads(stdout)
        if result.get("errors"):
            raise ValueError("GitHub review query returned errors")
        data = result["data"]
        pr = data["repository"]["pullRequest"]
        if pr["state"] != "OPEN" or pr["isCrossRepository"] is not False or pr["headRefOid"] != head:
            raise ReviewHeadChanged
        return data

    async def thread_link(thread: dict[str, Any], author: str) -> str | None:
        thread_id = thread["id"]
        seen: set[str] = set()
        while thread and thread["isResolved"] is False and thread["isOutdated"] is False:
            link = _thread_feedback(thread, head, author, base_url, trusted_only=trusted_only)
            if link is not None:
                return link
            before = _previous_page(thread["comments"], seen)
            if before is None:
                break
            data = await load(_THREAD_QUERY, ["-f", f"thread={thread_id}", "-f", f"before={before}"])
            thread = data["node"]
        return None

    links: dict[str, None] = {}
    pending: dict[str, str | None] = {"reviewBefore": None, "threadBefore": None}
    seen: dict[str, set[str]] = {name: set() for name in pending}
    try:
        while pending and len(links) < _MAX_FEEDBACK_LINKS:
            fields = [
                "-F", f"reviews={'true' if 'reviewBefore' in pending else 'false'}",
                "-F", f"threads={'true' if 'threadBefore' in pending else 'false'}",
            ]
            for key, cursor in pending.items():
                if cursor:
                    fields.extend(("-f", f"{key}={cursor}"))
            data = await load(_REVIEW_QUERY, fields)
            pr = data["repository"]["pullRequest"]
            if "reviewBefore" in pending:
                reviews = pr["latestOpinionatedReviews"]
                for review in reviews["nodes"]:
                    if (
                        review["state"] == "CHANGES_REQUESTED" and (review["commit"] or {}).get("oid") == head
                        and (not trusted_only or _trusted_reviewer(review))
                    ):
                        link = _feedback_link(review["url"], base_url)
                        if link is not None:
                            links[link] = None
                pending["reviewBefore"] = _previous_page(reviews, seen["reviewBefore"])
            if "threadBefore" in pending:
                threads = pr["reviewThreads"]
                author = ((pr["author"] or {}).get("login") or "").casefold()
                for thread in threads["nodes"]:
                    if len(links) >= _MAX_FEEDBACK_LINKS:
                        break
                    link = await thread_link(thread, author)
                    if link is not None:
                        links[link] = None
                pending["threadBefore"] = _previous_page(threads, seen["threadBefore"])
            pending = {name: cursor for name, cursor in pending.items() if cursor is not None}
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return tuple(links)[:_MAX_FEEDBACK_LINKS]


def open_pr_head(status: dict[str, Any] | None, *, repository: str, branch: str, base_branch: str) -> str:
    """Return the live head only for an open PR on the recorded repository and branches."""
    if status is None or status["state"] not in ("open", "draft"):
        return ""
    head = status.get("head")
    if (
        head is None or head["repository"].casefold() != repository.casefold()
        or head["branch"] != branch or head["base_branch"] != base_branch
    ):
        return ""
    return head["commit"]


async def find_existing_pr_with_gh(
    gh_program: str, request: PRRequest, *, repo_selector: str, run_gh: _GhRunner,
) -> PRInfo | None:
    from nekopower.host.worktrees import PRInfo, WorktreeError, _failure

    args = ["pr", "list", "--repo", repo_selector]
    args.extend([
        "--head",
        request.branch,
        "--base",
        request.base_branch,
        "--state",
        "open",
        "--json",
        "url,number,headRefName,baseRefName,isCrossRepository",
        "--limit",
        "10",
    ])
    returncode, stdout, stderr = await run_gh(gh_program, request.repo_root, args, action="pr list")
    if returncode != 0:
        raise WorktreeError(_failure(f"{gh_program} pr list", stderr or stdout))
    raw = stdout.decode("utf-8", "replace").strip()
    if not raw:
        return None
    try:
        items = json.loads(raw)
    except ValueError as exc:
        # Windows .cmd shims (for instance when cmd AutoRun runs ``chcp``) or wrapper scripts
        # may emit plain-text lines before the JSON array; retry from each ``[`` line onward.
        items = None
        offset = 0
        for line in raw.splitlines(keepends=True):
            if line.lstrip().startswith("["):
                with contextlib.suppress(ValueError):
                    items = json.loads(raw[offset:])
                    break
            offset += len(line)
        if items is None:
            raise WorktreeError(f"{gh_program} pr list returned invalid JSON: {exc}") from exc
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
        if number is None:
            num_match = re.search(r"/pull/(\d+)(?:$|[/?#])", url)
            number = int(num_match.group(1)) if num_match else None
        return PRInfo(url=url, number=number)
    return None


async def create_pr_with_gh(
    gh_program: str, request: PRRequest, *, repo_selector: str, run_gh: _GhRunner,
) -> PRInfo:
    from nekopower.host.worktrees import PRInfo, WorktreeError, _failure

    args = ["pr", "create", "--repo", repo_selector]
    args.extend([
        "--head",
        request.branch,
        "--base",
        request.base_branch,
        "--title",
        request.title,
        "--body-file",
        "-",
    ])
    if request.draft:
        args.append("--draft")
    returncode, stdout, stderr = await run_gh(
        gh_program,
        request.repo_root,
        args,
        stdin_bytes=request.body.encode("utf-8"),
        action="pr create",
    )
    if returncode != 0:
        combined = (stderr + b"\n" + stdout).decode("utf-8", "replace")
        if "already exists" in combined.lower():
            with contextlib.suppress(WorktreeError):
                recovered = await find_existing_pr_with_gh(
                    gh_program, request, repo_selector=repo_selector, run_gh=run_gh,
                )
                if recovered is not None:
                    return recovered
        raise WorktreeError(_failure(f"{gh_program} pr create", stderr or stdout))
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
    num_match = re.search(r"/pull/(\d+)(?:$|[/?#])", url)
    number = int(num_match.group(1)) if num_match else None
    return PRInfo(url=url, number=number)
