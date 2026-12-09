"""Read GitHub PR feedback through the bundled plugin when it is running."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from nekopower.host.plugin_runs import plugin_server_url
from nekopower.host.pull_requests import ReviewHeadChanged
from utils.github_pr import GITHUB_PR_PLUGIN_READ_PATH
from utils.internal_http_client import attach_internal_service_proof, get_internal_http_client


class GitHubPluginReader:
    def __init__(self, enabled: Callable[[], bool]) -> None:
        self._enabled = enabled

    async def _read(self, url: str, *, head: str = "", trusted_only: bool = False) -> dict[str, Any]:
        if not self._enabled():
            return {}
        try:
            client = get_internal_http_client()
            request = client.build_request(
                "POST",
                f"{plugin_server_url()}{GITHUB_PR_PLUGIN_READ_PATH}",
                json={"url": url, "head": head, "trusted_only": trusted_only},
                timeout=27.0 if head else 11.0,
            )
            await attach_internal_service_proof(request, sign_in_local_mode=True)
            response = await client.send(request)
            if response.status_code != 200:
                return {}
            result = response.json()
            return result if isinstance(result, dict) else {}
        except (httpx.HTTPError, ValueError):
            return {}

    async def status(self, url: str) -> dict[str, Any] | None:
        result = (await self._read(url)).get("status")
        if not isinstance(result, dict) or result.get("url") != url:
            return None
        if result.get("state") not in ("open", "draft", "closed", "merged", "unavailable"):
            return None
        if not isinstance(result.get("number"), int):
            return None
        head = result.get("head")
        if head is not None and (
            not isinstance(head, dict)
            or not all(isinstance(head.get(key), str) for key in ("repository", "branch", "base_branch", "commit"))
        ):
            return None
        return result

    async def review_feedback(self, url: str, head: str, *, trusted_only: bool = False) -> tuple[str, ...] | None:
        result = await self._read(url, head=head, trusted_only=trusted_only)
        if result.get("head_changed") is True:
            raise ReviewHeadChanged
        feedback = result.get("feedback")
        return tuple(feedback) if isinstance(feedback, list) and all(isinstance(link, str) for link in feedback) else None
