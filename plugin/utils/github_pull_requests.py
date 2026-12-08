"""GitHub CLI adapter for reading the status of a delivered pull request."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

_PR_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/([1-9][0-9]{0,14})", re.ASCII)
_STATUS_FIELDS = "state,isDraft,reviewDecision,statusCheckRollup"
_PR_STATES = {"OPEN": "open", "CLOSED": "closed", "MERGED": "merged"}
_REVIEW_STATES = {
    "APPROVED": "approved",
    "CHANGES_REQUESTED": "changesRequested",
    "REVIEW_REQUIRED": "reviewRequired",
}
_PASSED = {"SUCCESS", "NEUTRAL", "SKIPPED"}
_FAILED = {"FAILURE", "ERROR", "ACTION_REQUIRED", "CANCELLED", "STARTUP_FAILURE", "STALE", "TIMED_OUT"}
_PENDING = {"PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS", "REQUESTED", "WAITING"}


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


async def read_status(
    url: str, run: Callable[[list[str]], Awaitable[tuple[int, bytes, bytes]]]
) -> dict[str, Any] | None:
    """Read a GitHub.com PR through the supplied non-interactive gh runner."""
    match = _PR_URL.fullmatch(url)
    if match is None:
        return None
    repo, number = match.groups()
    if any(part in (".", "..") for part in repo.split("/")):
        return None
    result = {"url": url, "number": int(number), "state": "unavailable", "checks": None, "review": None}
    returncode, stdout, _ = await run([
        "pr", "view", number, "--repo", f"github.com/{repo}", "--json", _STATUS_FIELDS,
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
    review = data.get("reviewDecision")
    return {
        **result,
        "state": state,
        "checks": _check_status(data.get("statusCheckRollup")),
        "review": _REVIEW_STATES.get(review) if isinstance(review, str) else None,
    }
