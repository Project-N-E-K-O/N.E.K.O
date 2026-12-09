"""Read tracked GitHub PRs in the bundled plugin process."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
from typing import Any

from plugin.sdk.plugin import NekoPluginBase, neko_plugin, plugin_entry
from utils.github_pr import ReviewHeadChanged, read_review_feedback, read_status


def _read_gh(args: list[str]) -> tuple[int, bytes, bytes]:
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    environment.update(GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        result = subprocess.run(
            ["gh", *args], cwd=tempfile.gettempdir(), env=environment,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=8.0, creationflags=flags,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1, b"", b""
    return result.returncode, result.stdout, result.stderr


async def _run_gh(args: list[str]) -> tuple[int, bytes, bytes]:
    return await asyncio.to_thread(_read_gh, args)


@neko_plugin
class GitHubPRPlugin(NekoPluginBase):
    @plugin_entry(id="pr_read", timeout=25.0, metadata={"agent_hidden": True, "host_only": True})
    async def pr_read(self, url: str, head: str = "", trusted_only: bool = False) -> dict[str, Any]:
        if not head:
            return {"status": await read_status(url, _run_gh)}
        try:
            async with asyncio.timeout(24.0):
                return {"feedback": await read_review_feedback(url, head, _run_gh, trusted_only=trusted_only)}
        except ReviewHeadChanged:
            return {"head_changed": True}
        except TimeoutError:
            return {"feedback": None}
