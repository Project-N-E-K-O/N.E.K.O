"""Read-only publish status of a workbench project."""

from __future__ import annotations

import asyncio
import subprocess

import pytest

from plugin.neko_plugin_cli.repo_state import RepoState
from plugin.server.application import plugin_publish_status as publish_status
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure import authoring_project_store as store


def test_unknown_project_is_reported_as_not_found(monkeypatch):
    monkeypatch.setattr(store, "list_records", lambda: [])
    with pytest.raises(ServerDomainError) as caught:
        asyncio.run(publish_status.get_publish_status("missing"))
    assert caught.value.status_code == 404
    assert caught.value.code == "PROJECT_NOT_FOUND"


def test_project_without_a_repository_skips_every_remote_read(monkeypatch, tmp_path):
    (tmp_path / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nname = "Demo"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    record = store.ProjectRecord("p1", tmp_path, "2026-11-05T00:00:00+00:00")
    monkeypatch.setattr(store, "list_records", lambda: [record])

    async def forbidden(*args, **kwargs):
        raise AssertionError("GitHub must not be read without a GitHub origin")

    monkeypatch.setattr(publish_status, "read_remote_github", forbidden)
    result = asyncio.run(publish_status.get_publish_status("p1"))
    assert result["plugin_id"] == "demo"
    assert result["version"] == "0.1.0"
    assert result["repository"]["is_repository"] is False
    assert result["repository"]["tag"] == "v0.1.0"
    assert result["remote"] is None
    assert set(result["actions"].values()) == {"ADD"}
    # Without its own repository there is no workspace history to show.
    assert result["workspace"] is None



def test_fresh_is_passed_through_to_the_remote_read(monkeypatch, tmp_path):
    state = RepoState(
        git_available=True,
        is_repository=True,
        tag="v0.1.0",
        github_repository="owner/repo",
        branch="main",
        head="a" * 40,
        detached=False,
        dirty_paths=("notes.txt",),
    )
    local = publish_status.LocalStatus(tmp_path, "demo", "0.1.0", state, {}, "demo-0.2.0.neko-plugin")
    monkeypatch.setattr(publish_status, "published_package_name", lambda _local: "demo-0.1.0.neko-plugin")
    monkeypatch.setattr(publish_status, "read_local_status", lambda _id: local)
    calls = []

    async def remote(*args, fresh=False):
        calls.append((args, fresh))
        return {"reachable": True}

    monkeypatch.setattr(publish_status, "read_remote_github", remote)
    result = asyncio.run(publish_status.get_publish_status("p1", fresh=True))
    assert calls == [(("owner/repo", "a" * 40, "v0.1.0", "demo", "demo-0.1.0.neko-plugin"), True)]
    assert result["repository"]["dirty_paths"] == ("notes.txt",)
    assert result["repository"]["detached"] is False
    # The page shows the server's quoted push command rather than building one.
    assert result["repository"]["push_command"] == "git push -u origin HEAD"
    assert result["repository"]["branch_argument"] == "main"
    assert result["repository"]["upstream_argument"] is None
    assert isinstance(result["plugin_dir_argument"], str)


def test_a_release_keeps_the_package_name_its_own_tag_set(monkeypatch, tmp_path):
    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
            cwd=tmp_path, check=True, capture_output=True,
        )

    def write_workflow(package_name):
        workflow.write_text(
            render_release_workflow(PluginSpec(plugin_id="demo"), package_name=package_name),
            encoding="utf-8",
        )

    from plugin.neko_plugin_cli.templates.generator import PluginSpec, render_release_workflow

    workflow = tmp_path / ".github" / "workflows" / "release.yml"
    workflow.parent.mkdir(parents=True)
    (tmp_path / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nname = "Demo"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    write_workflow("demo-0.1.0.neko-plugin")
    git("init", "-b", "main")
    git("add", "-A")
    git("commit", "-m", "v0.1.0")
    record = store.ProjectRecord("p1", tmp_path, "2026-11-05T00:00:00+00:00")
    monkeypatch.setattr(store, "list_records", lambda: [record])

    # No such tag here: a Release made from another clone may use another name.
    local = publish_status.read_local_status("p1")
    assert local.package_name == "demo-0.1.0.neko-plugin"
    assert publish_status.published_package_name(local) is None

    git("tag", "v0.1.0")
    write_workflow("demo-0.2.0.neko-plugin")
    local = publish_status.read_local_status("p1")
    assert local.package_name == "demo-0.2.0.neko-plugin"
    assert publish_status.published_package_name(local) == "demo-0.1.0.neko-plugin"
