"""Pull-request operations supplied to the host by a trusted provider."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from utils.github_pr import ReviewHeadChanged as ReviewHeadChanged

if TYPE_CHECKING:
    from nekopower.host.worktrees import PRRequest


@dataclass(frozen=True)
class PRInfo:
    """Identity of an existing or newly created pull request."""

    url: str
    number: int | None = None


class PullRequestError(Exception):
    """The provider could not complete a pull-request operation."""


class PullRequestReader(Protocol):
    """Read PR information for a URL verified by the host."""

    async def status(self, url: str) -> dict[str, Any] | None:
        """Return state, number, and any verified head, with None for an invalid URL.

        Use the "unavailable" state for an unreachable PR. A verified head
        includes the repository, source branch, base branch, and commit.
        """
        ...

    async def review_feedback(self, url: str, head: str, *, trusted_only: bool = False) -> tuple[str, ...] | None:
        """Return published review links, an empty tuple for no feedback, or None if unavailable.

        Raise ReviewHeadChanged if the PR is no longer open on the requested
        commit. When trusted_only is set, include only trusted reviewers.
        """
        ...



class PullRequestProvider(PullRequestReader, Protocol):
    """Publish to the repository and branches verified by the host."""

    async def find(self, repository: str, request: PRRequest) -> PRInfo | None:
        """Find an open PR for this branch pair. Raise on lookup failure."""
        ...

    async def create(self, repository: str, request: PRRequest) -> PRInfo:
        """Create a PR after the host pushes its branch, honoring the requested draft state."""
        ...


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
