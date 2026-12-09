"""Host-side GitHub CLI reader for delivered pull requests."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import SplitResult, urlsplit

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
_REVIEW_FRAGMENT = re.compile(r"(?:discussion_r|pullrequestreview-)[1-9][0-9]*", re.ASCII)
_PUBLISHED_REVIEW = {"APPROVED", "CHANGES_REQUESTED", "COMMENTED"}
_MAX_FEEDBACK_LINKS = 8
_REVIEW_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $before: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      state isCrossRepository headRefOid
      latestOpinionatedReviews(last: 30) { nodes { state url commit { oid } } }
      reviewThreads(last: 40, before: $before) {
        pageInfo { hasPreviousPage startCursor }
        nodes {
          isResolved isOutdated
          comments(first: 1) { nodes { url pullRequestReview { state submittedAt commit { oid } } } }
        }
      }
    }
  }
}
"""


def _check_status(checks: Any) -> str | None:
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
    if states & _FAILED:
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
    return {
        **result,
        "state": state,
        "checks": _check_status(data.get("statusCheckRollup")),
        "review": _REVIEW_STATES.get(review) if isinstance(review, str) else None,
        **({"head": head} if head is not None else {}),
    }


def _feedback_urls(pr: dict[str, Any], head: str, base_url: str) -> list[str]:
    """Keep links to published reviews and open discussions written against this commit."""
    urls = []
    for review in pr["latestOpinionatedReviews"]["nodes"]:
        if review["state"] == "CHANGES_REQUESTED" and (review["commit"] or {}).get("oid") == head:
            urls.append(review["url"])
    for thread in pr["reviewThreads"]["nodes"]:
        if thread["isResolved"] is not False or thread["isOutdated"] is not False:
            continue
        for comment in thread["comments"]["nodes"]:
            review = comment["pullRequestReview"]
            if (
                review and review["state"] in _PUBLISHED_REVIEW and review["submittedAt"]
                and (review["commit"] or {}).get("oid") == head
            ):
                urls.append(comment["url"])
    links = []
    for url in urls:
        if not isinstance(url, str):
            continue
        page, _, fragment = url.partition("#")
        if page.casefold() == base_url.casefold() and _REVIEW_FRAGMENT.fullmatch(fragment):
            links.append(f"{base_url}#{fragment}")
    return links


async def read_review_feedback(
    url: str, head: str, run: Callable[[list[str]], Awaitable[tuple[int, bytes, bytes]]],
) -> tuple[str, ...]:
    """Read actionable reviewer links, without importing comment text."""
    parsed = _parse_pr_url(url)
    if parsed is None:
        return ()
    target, repo, number = parsed
    if target.scheme != "https" or target.netloc.lower() != "github.com":
        return ()
    owner, name = repo.split("/")
    base_url = f"https://github.com/{repo}/pull/{number}"
    args = [
        "api", "--hostname", "github.com", "graphql", "-f", f"query={_REVIEW_QUERY}",
        "-f", f"owner={owner}", "-f", f"repo={name}", "-F", f"number={number}",
    ]
    before = []
    seen_cursors: set[str] = set()
    links: dict[str, None] = {}
    while len(links) < _MAX_FEEDBACK_LINKS:
        returncode, stdout, _ = await run([*args, *before])
        if returncode != 0:
            return ()
        try:
            data = json.loads(stdout)
            pr = data["data"]["repository"]["pullRequest"]
            if (
                data.get("errors") or pr["state"] != "OPEN" or pr["isCrossRepository"] is not False
                or pr["headRefOid"] != head
            ):
                return ()
            links.update(dict.fromkeys(_feedback_urls(pr, head, base_url)))
            page = pr["reviewThreads"]["pageInfo"]
            if not page["hasPreviousPage"]:
                break
            cursor = page["startCursor"]
            if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                return ()
            seen_cursors.add(cursor)
            before = ["-f", f"before={cursor}"]
        except (AttributeError, KeyError, TypeError, ValueError):
            return ()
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
