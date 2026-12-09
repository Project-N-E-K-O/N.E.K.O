from __future__ import annotations

import json
import tomllib
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

import config
from app.agent_server import github_pr_plugin
from nekopower.host._github_pull_requests import GitHubPullRequests
from plugin._types.exceptions import PluginExecutionError
from plugin.core import host as host_module
from plugin.core.host import PluginHost
from plugin.plugins import github_pr as bundled_plugin
from plugin.server.routes import github_pr as github_pr_routes
from plugin.settings import BUILTIN_PLUGIN_CONFIG_ROOT
from utils import instance_access
from utils.github_pr import GITHUB_PR_PLUGIN_READ_PATH, ReviewHeadChanged


pytestmark = pytest.mark.plugin_integration
_PR_URL = "https://github.com/example/project/pull/4"
_HEAD = "a" * 40


async def test_github_pr_host_reads_from_signed_bundled_plugin(monkeypatch, tmp_path):
    port = 49379
    key = "test-instance-secret"
    monkeypatch.setattr(config, "USER_PLUGIN_SERVER_PORT", port)
    monkeypatch.setattr(instance_access, "instance_key", lambda: key)
    monkeypatch.setattr("utils.deployment.is_behind_proxy", lambda: False)
    monkeypatch.setattr("utils.deployment.is_remote_backend_deployment", lambda: False)

    async def fake_gh(args):
        if args[0] == "pr":
            assert args[:5] == ["pr", "view", "4", "--repo", "github.com/example/project"]
            result = {"state": "OPEN", "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "FAILURE"}]}
        else:
            assert args[:4] == ["api", "--hostname", "github.com", "graphql"]
            result = {"data": {"repository": {"pullRequest": {
                "state": "OPEN",
                "isCrossRepository": False,
                "headRefOid": _HEAD,
                "author": {"login": "author"},
                "latestOpinionatedReviews": {
                    "pageInfo": {"hasPreviousPage": False},
                    "nodes": [{
                        "state": "CHANGES_REQUESTED",
                        "url": _PR_URL + "#pullrequestreview-21",
                        "commit": {"oid": _HEAD},
                        "authorAssociation": "MEMBER",
                        "author": {"__typename": "User", "login": "reviewer"},
                    }],
                },
                "reviewThreads": {"pageInfo": {"hasPreviousPage": False}, "nodes": []},
            }}}}
        return 0, json.dumps(result).encode(), b""

    monkeypatch.setattr(bundled_plugin, "_run_gh", fake_gh)
    plugin = object.__new__(bundled_plugin.GitHubPRPlugin)

    async def run_entry(entry, payload, *, timeout):
        assert entry == "pr_read"
        return await plugin.pr_read(**payload)

    async def unexpected_entry(*args, **kwargs):
        pytest.fail("A non-bundled plugin must never be used")

    builtin = SimpleNamespace(
        config_path=BUILTIN_PLUGIN_CONFIG_ROOT / "github_pr" / "plugin.toml",
        is_alive=lambda: True,
        trigger_host_only=run_entry,
    )
    outsider = SimpleNamespace(
        config_path=tmp_path / "github_pr" / "plugin.toml",
        is_alive=lambda: True,
        trigger_host_only=unexpected_entry,
    )
    hosts = {"github_pr": builtin}
    monkeypatch.setattr(github_pr_routes.state, "get_plugin_hosts_snapshot_cached", lambda **kw: hosts.copy())

    app = FastAPI()
    app.include_router(github_pr_routes.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
        monkeypatch.setattr(github_pr_plugin, "get_internal_http_client", lambda: client)
        url = github_pr_plugin.plugin_server_url() + GITHUB_PR_PLUGIN_READ_PATH
        response = await client.post(url, json={"url": _PR_URL})
        assert response.status_code == 403
        proof = instance_access.internal_service_proof(key, "POST", GITHUB_PR_PLUGIN_READ_PATH, port=port + 1)
        response = await client.post(url, json={"url": _PR_URL}, headers={instance_access.INTERNAL_SERVICE_HEADER: proof})
        assert response.status_code == 403

        async def fallback(program, cwd, args, **kwargs):
            if hosts["github_pr"] is builtin:
                pytest.fail("Authenticated plugin reads must not also call the fallback")
            assert args[0:2] == ["pr", "view"]
            return 0, b'{"state":"MERGED"}', b""

        reader = github_pr_plugin.GitHubPluginReader(lambda: True)
        provider = GitHubPullRequests(fallback, reader=reader)
        assert (await provider.status(_PR_URL))["auto_repair_checks_failed"] is True
        assert await provider.review_feedback(_PR_URL, _HEAD, trusted_only=True) == (
            _PR_URL + "#pullrequestreview-21",
        )
        with pytest.raises(ReviewHeadChanged):
            await provider.review_feedback(_PR_URL, "b" * 40)

        hosts["github_pr"] = outsider
        assert (await provider.status(_PR_URL))["state"] == "merged"


async def test_bundled_manifest_loads_with_host_only_entry(monkeypatch):
    monkeypatch.setattr(host_module, "_refresh_child_storage_layout_env", lambda _: None)
    manifest = BUILTIN_PLUGIN_CONFIG_ROOT / "github_pr" / "plugin.toml"
    with manifest.open("rb") as stream:
        metadata = tomllib.load(stream)
    assert metadata["plugin_runtime"]["auto_start"] is False
    host = PluginHost("github_pr", metadata["plugin"]["entry"], manifest, source_only=True)
    try:
        await host.start(startup_timeout=10, startup_failure="abort")
        args = {"url": "not-a-pr"}
        with pytest.raises(PluginExecutionError, match="pr_read"):
            await host.trigger("pr_read", {**args, "host_only": True}, timeout=3)
        with pytest.raises(PluginExecutionError, match="pr_read"):
            await host.trigger_custom_event("plugin_entry", "pr_read", args, timeout=3)
        assert await host.trigger_host_only("pr_read", args, timeout=3) == {"status": None}
    finally:
        if host.process.is_alive():
            await host.shutdown(timeout=2)
