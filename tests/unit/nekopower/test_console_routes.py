"""The routes the console pages use (``app/agent_server/api_console.py``), over a real host.

The router is built the way the agent process builds it, around a host whose
files live in a temporary directory and whose dsh is a stand-in.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from nekopower.acp.catalog import CATALOG
from nekopower.dsh import DshUnavailable
from nekopower.dsh.profile import DshPluginError

from .host_fakes import FakeDshPlugins, make_host

TOKEN = "token-of-this-launch"
HEADERS = {TOKEN_HEADER: TOKEN}


class Installation:
    """What the host reads and asks of a dsh installation."""

    def __init__(self) -> None:
        self.is_installed = False
        self.removed_with: list[bool] = []
        self.fail_with: str | None = None
        self.hold: asyncio.Event | None = None
        self.last_error: str | None = None
        self.downloading = False
        self.plugin_manager = FakeDshPlugins(({"name": "a-plugin", "version": "1.0.0", "enabled": True},))

    def installed(self) -> bool:
        return self.is_installed

    def status(self) -> dict[str, Any]:
        return {
            "version": "0.2.1rc2", "supported": True, "installed": self.is_installed,
            "downloading": self.downloading, "last_error": self.last_error,
        }

    def forget_session(self, session_dir: Path) -> bool:
        return True

    async def install(self, on_progress: Any = None) -> dict[str, Any]:
        self.downloading, self.last_error = True, None
        try:
            if self.hold is not None:
                await self.hold.wait()
            if self.fail_with is not None:
                self.last_error = self.fail_with
                raise DshUnavailable(self.fail_with)
            self.is_installed = True
        finally:
            self.downloading = False
        return self.status()

    async def uninstall(self, *, purge: bool = False) -> dict[str, Any]:
        self.removed_with.append(purge)
        self.is_installed = False
        return self.status()


async def a_model() -> dict[str, Any]:
    return {"model": "agent-model", "base_url": "http://models.test/v1", "api_key": "k"}


@pytest.fixture
async def console(tmp_path: Path, monkeypatch) -> Any:
    """``(client, host, opened)``: a client of the routes, the host behind them, the directories shown."""
    installation = Installation()
    host = make_host(tmp_path, None, dsh=installation, task_agent_model=a_model)
    host.installation = installation
    opened: list[Path] = []

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN, open_directory=opened.append))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        yield client, host, opened
    await host.shutdown()


async def _until(client: httpx.AsyncClient, wanted: Any) -> dict[str, Any]:
    for _ in range(200):
        dsh = (await client.get("/console/runtime", headers=HEADERS)).json()["dsh"]
        if wanted(dsh):
            return dsh
        await asyncio.sleep(0.01)
    raise AssertionError(f"dsh stayed {dsh}")


# ---------------------------------------------------------------------------
# Who may ask
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("headers", [{}, {TOKEN_HEADER: "another"}, {TOKEN_HEADER: ""}])
async def test_no_route_answers_without_the_token_of_this_launch(console, headers):
    client, host, opened = console
    assert (await client.get("/console/runtime", headers=headers)).status_code == 403
    assert (await client.get("/console/permissions", headers=headers)).status_code == 403
    refused = await client.post("/console/permissions", headers=headers, json={"category": "run_command", "mode": "allow"})
    assert refused.status_code == 403 and refused.json()["detail"] == {"code": "forbidden"}
    assert (await client.post("/console/runtime/dsh/install", headers=headers)).status_code == 403
    assert (await client.post("/console/places/open", headers=headers, json={"key": "space"})).status_code == 403
    # Nothing was done on the way to the refusal.
    assert await host.permission_store.mode("run_command") == "first_ask"
    assert not host.installation.is_installed and opened == []


async def test_a_launch_without_a_token_answers_nobody(tmp_path):
    host = make_host(tmp_path, None, dsh=Installation())

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: ""))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        assert (await client.get("/console/runtime", headers={TOKEN_HEADER: ""})).status_code == 403
    await host.shutdown()


# ---------------------------------------------------------------------------
# The runtime
# ---------------------------------------------------------------------------


async def test_the_runtime_page_reads_dsh_and_its_plugins_and_sets_the_preference(console):
    client, host, _ = console
    seen = (await client.get("/console/runtime", headers=HEADERS)).json()
    assert seen["success"] is True and seen["dsh"]["installed"] is False and seen["dsh"]["preference"] == "builtin"
    assert seen["dsh"]["sessions"] == 0 and seen["dsh"]["last_error_code"] is None
    assert seen["plugins"] == [{"name": "a-plugin", "version": "1.0.0", "enabled": True}]

    # By the name of a runtime. What an earlier build called "auto" is the built-in one.
    for preference, default in (("dsh", "dsh"), ("auto", "builtin"), ("dsh", "dsh"), ("builtin", "builtin")):
        changed = await client.post("/console/runtime/preference", headers=HEADERS, json={"preference": preference})
        assert changed.json()["dsh"]["preference"] == default == await host.default_runtime()
    for preference in ("nowhere", "", " ", None):
        refused = await client.post("/console/runtime/preference", headers=HEADERS, json={"preference": preference})
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == "bad_preference"
    assert await host.default_runtime() == "builtin"


async def test_every_runtime_is_listed_with_what_it_can_do_and_the_default_is_set_by_name(console):
    client, host, _ = console
    assert (await client.get("/console/runtimes")).status_code == 403
    seen = (await client.get("/console/runtimes", headers=HEADERS)).json()
    assert seen["success"] is True and seen["default"] == "builtin"
    builtin, dsh, *others = seen["runtimes"]
    # Then the agents of the catalog, each by the name it goes by on a page; its own name is the ledger's.
    assert [(item["name"], item["display"]) for item in others] == [
        (kind.id, kind.display) for kind in CATALOG
    ]
    assert (builtin["name"], builtin["installed"], builtin["default"]) == ("builtin", True, True)
    assert (dsh["name"], dsh["installed"], dsh["default"], dsh["sessions"], dsh["last_error"]) == ("dsh", False, False, 0, None)
    assert dsh["display"] == "DeepSeek Harness"
    # What a page goes by instead of the name: flags and codes, and none of the host's hooks.
    assert builtin["capabilities"]["redirect"] is True and dsh["capabilities"]["redirect"] is False
    assert (builtin["capabilities"]["per_session_model"], dsh["capabilities"]["per_session_model"]) == (True, False)
    assert set(builtin["capabilities"]) == set(dsh["capabilities"])
    assert not {"native_actions", "has_transcript"} & set(dsh["capabilities"])

    # One that is not installed may be set; new work goes to the built-in one until it is.
    changed = (await client.post("/console/runtimes/default", headers=HEADERS, json={"runtime": "dsh"})).json()
    assert changed["default"] == "dsh" and [item["name"] for item in changed["runtimes"] if item["default"]] == ["dsh"]
    for runtime in ("nowhere", "", "auto", None):
        refused = await client.post("/console/runtimes/default", headers=HEADERS, json={"runtime": runtime})
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == "bad_preference"
    assert await host.default_runtime() == "dsh"


async def test_a_runtime_is_installed_and_removed_by_its_name(console):
    client, host, _ = console
    for name in ("builtin", "nowhere"):
        for path in ("", "/install", "/uninstall"):
            ask = client.get if not path else client.post
            assert (await ask(f"/console/runtimes/{name}{path}", headers=HEADERS)).status_code == 404
    host.installation.fail_with = "dsh: no host delivered the file"
    await client.post("/console/runtimes/dsh/install", headers=HEADERS)

    async def listed(wanted: Any) -> dict[str, Any]:
        for _ in range(200):
            item = (await client.get("/console/runtimes", headers=HEADERS)).json()["runtimes"][1]
            if wanted(item):
                return item
            await asyncio.sleep(0.01)
        raise AssertionError(item)

    failed = await listed(lambda item: not item["installing"])
    assert failed["installed"] is False and "no host delivered" in failed["install_error"]

    host.installation.fail_with, host.installation.hold = None, asyncio.Event()
    under_way = (await client.post("/console/runtimes/dsh/install", headers=HEADERS)).json()["runtimes"][1]
    assert under_way["installing"] is True and under_way["install_error"] is None
    refused = await client.post("/console/runtimes/dsh/uninstall", headers=HEADERS)
    assert refused.status_code == 409
    host.installation.hold.set()
    await listed(lambda item: item["installed"] and not item["installing"])
    one = (await client.get("/console/runtimes/dsh", headers=HEADERS)).json()["runtime"]
    assert one["installed"] is True and one["installation"]["version"] == "0.2.1rc2"
    assert (one["installing"], one["install_error"]) == (False, None)

    # The default stays as it was set when the runtime goes.
    await host.set_default_runtime("dsh")
    removed = (await client.post("/console/runtimes/dsh/uninstall", headers=HEADERS, json={"purge": True})).json()
    assert removed["runtimes"][1]["installed"] is False and host.installation.removed_with == [True]
    assert removed["default"] == "dsh"


async def test_installing_dsh_runs_behind_the_request_and_the_status_says_how_it_went(console):
    client, host, _ = console
    host.installation.hold = asyncio.Event()
    started = (await client.post("/console/runtime/dsh/install", headers=HEADERS)).json()
    assert started["dsh"]["downloading"] is True and started["dsh"]["installed"] is False
    # A second press while it runs starts nothing more, and it cannot be removed meanwhile.
    await client.post("/console/runtime/dsh/install", headers=HEADERS)
    busy = await client.post("/console/runtime/dsh/uninstall", headers=HEADERS, json={})
    assert busy.status_code == 409 and busy.json()["detail"]["code"] == "dsh_downloading"
    host.installation.hold.set()
    done = await _until(client, lambda dsh: dsh["installed"])
    assert done["downloading"] is False and done["last_error"] is None


async def test_a_download_that_fails_is_told_with_a_code_the_page_has_words_for(console):
    client, host, _ = console
    host.installation.fail_with = "dsh could not be downloaded (https://files.pythonhosted.org/packages: ConnectTimeout)"
    await client.post("/console/runtime/dsh/install", headers=HEADERS)
    failed = await _until(client, lambda dsh: dsh["last_error"])
    assert failed["installed"] is False and failed["last_error_code"] == "dsh_download"
    assert "ConnectTimeout" in failed["last_error"]
    # Trying again clears what the last try left.
    host.installation.fail_with = None
    await client.post("/console/runtime/dsh/install", headers=HEADERS)
    assert (await _until(client, lambda dsh: dsh["installed"]))["last_error_code"] is None


async def test_the_plugins_of_dsh_are_changed_behind_the_request(console):
    client, host, _ = console
    plugins = host.installation.plugin_manager

    async def post(route: str, **payload: Any) -> httpx.Response:
        return await client.post(f"/console/runtime/dsh/{route}", headers=HEADERS, json=payload)

    started = await post("plugins/install", package="dsh-free-search", confirmed=True)
    assert started.status_code == 200 and started.json()["plugins"] == plugins.plugins
    # Only ``true`` confirms: a page that sends something else did not have the user say so.
    for confirmed in ("true", 1, None, False):
        await post("plugins/install", package="x", confirmed=confirmed)
    await post("plugins/install", confirmed=True)
    await post("plugins/enable", name="x")
    await post("plugins/enable", name="x", confirmed=True)
    await post("plugins/disable", name="x", confirmed=True)
    await post("plugins/remove", name=["x"])
    await post("restart")
    assert plugins.started == [
        ("install", "dsh-free-search", True), *[("install", "x", False)] * 4, ("install", "", True),
        ("enable", "x", False), ("enable", "x", True), ("disable", "x", False), ("remove", "", False), ("restart", "", False),
    ]

    plugins.stoppable = True
    assert (await post("plugins/cancel")).status_code == 200
    plugins.stoppable = False
    refused = await post("plugins/cancel")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "dsh_plugin_not_stoppable"
    for code, status in (("dsh_plugin_unconfirmed", 400), ("dsh_plugin_bad_package", 400), ("dsh_plugin_busy", 409)):
        plugins.refusal = DshPluginError(code, "why")
        refused = await post("plugins/install", package="x", confirmed=True)
        assert refused.status_code == status and refused.json()["detail"] == {"code": code, "message": "why"}
    assert (await client.post("/console/runtime/dsh/restart", headers={TOKEN_HEADER: ""})).status_code == 403


async def test_removing_dsh_passes_on_whether_what_it_kept_goes_too(console):
    client, host, _ = console
    host.installation.is_installed = True
    kept = await client.post("/console/runtime/dsh/uninstall", headers=HEADERS, json={})
    assert kept.json()["dsh"]["installed"] is False
    host.installation.is_installed = True
    await client.post("/console/runtime/dsh/uninstall", headers=HEADERS, json={"purge": True})
    # Only ``true`` purges: a page that sends something else removes the program alone.
    host.installation.is_installed = True
    await client.post("/console/runtime/dsh/uninstall", headers=HEADERS, json={"purge": "yes"})
    assert host.installation.removed_with == [False, True, False]


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


async def test_the_permission_table_shows_each_category_and_what_auto_comes_to(console):
    client, _, _ = console
    seen = (await client.get("/console/permissions", headers=HEADERS)).json()
    rows = {row["category"]: row for row in seen["categories"]}
    assert list(rows) == [
        "workdir_files", "outside_read", "outside_write", "run_command",
        "keyboard_mouse", "browser", "headless_browser", "plugin_entry", "managed_delivery", "github_pr", "other", "open_session", "open_beside",
        "plugin_run",
    ]
    assert all(row["mode"] == "auto" for row in rows.values()) and seen["unreadable"] is False
    assert rows["run_command"]["auto"] == "first_ask" and rows["workdir_files"]["auto"] == "allow"
    # A boss starting another familiar that changes files: asked about once, and can be set here.
    assert rows["open_session"]["auto"] == "first_ask"
    # Another one beside a busy one, for something else (a category of its own): likewise.
    assert rows["open_beside"]["auto"] == "first_ask"
    # Starting or reloading a plugin a familiar writes: asked about first, and set here.
    assert rows["plugin_run"]["auto"] == "first_ask"
    # The tools of dsh plugins: confirmed at install, not asked for.
    assert rows["other"]["auto"] == "allow"
    assert seen["modes"] == ["auto", "first_ask", "always_ask", "allow", "deny"]


async def test_a_permission_is_set_and_a_change_on_an_older_view_is_refused(console):
    client, host, _ = console
    version = (await client.get("/console/permissions", headers=HEADERS)).json()["version"]
    changed = await client.post(
        "/console/permissions", headers=HEADERS,
        json={"category": "run_command", "mode": "always_ask", "expected_version": version},
    )
    rows = {row["category"]: row["mode"] for row in changed.json()["categories"]}
    assert rows["run_command"] == "always_ask" and changed.json()["version"] != version
    assert await host.permission_store.mode("run_command") == "always_ask"

    stale = await client.post(
        "/console/permissions", headers=HEADERS,
        json={"category": "run_command", "mode": "allow", "expected_version": version},
    )
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "stale"
    assert await host.permission_store.mode("run_command") == "always_ask"


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"category": "mcp_server", "mode": "allow"}, "bad_category"),
        ({"category": "something_new", "mode": "allow"}, "bad_category"),
        ({"category": "run_command", "mode": "yes"}, "bad_mode"),
        ({"category": "run_command", "mode": "allow", "expected_version": "1"}, "bad_version"),
        ({"category": "run_command", "mode": "allow", "expected_version": True}, "bad_version"),
    ],
)
async def test_what_is_no_setting_of_the_table_is_refused_and_changes_nothing(console, payload, code):
    client, host, _ = console
    refused = await client.post("/console/permissions", headers=HEADERS, json=payload)
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == code
    assert (await host.permission_store.snapshot())["categories"]["run_command"] == "auto"


async def test_a_permission_file_that_cannot_be_read_is_shown_as_such_and_not_overwritten(console):
    client, host, _ = console
    path = host.paths.permissions_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    assert (await client.get("/console/permissions", headers=HEADERS)).json()["unreadable"] is True
    refused = await client.post("/console/permissions", headers=HEADERS, json={"category": "run_command", "mode": "allow"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "permissions_unreadable"
    assert path.read_text(encoding="utf-8") == "{ not json"


async def test_a_permission_that_cannot_be_saved_is_told_and_is_not_shown_as_set(console, monkeypatch):
    client, host, _ = console
    store = host.permission_store
    version = (await client.get("/console/permissions", headers=HEADERS)).json()["version"]

    def full(*_args: Any) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(store, "_write", full)
    refused = await client.post(
        "/console/permissions", headers=HEADERS,
        json={"category": "run_command", "mode": "allow", "expected_version": version},
    )
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "permissions_not_saved"
    seen = (await client.get("/console/permissions", headers=HEADERS)).json()
    assert {row["category"]: row["mode"] for row in seen["categories"]}["run_command"] == "auto"
    # Nothing moved, so the same view can try again once the file can be written.
    assert seen["version"] == version
    monkeypatch.undo()
    changed = await client.post(
        "/console/permissions", headers=HEADERS,
        json={"category": "run_command", "mode": "allow", "expected_version": version},
    )
    assert changed.status_code == 200 and await store.mode("run_command") == "allow"


# ---------------------------------------------------------------------------
# The model's window
# ---------------------------------------------------------------------------


async def test_the_window_of_the_model_is_read_and_changed_and_goes_back_to_the_setting(console):
    from config.nekopower_settings import TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS

    client, _, _ = console
    window = (await client.get("/console/window", headers=HEADERS)).json()["window"]
    assert window["model"] == "agent-model" and window["set"] is None
    assert window["idle_compact_after"] == TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS and window["idle_compact_after_set"] is None

    changed = (await client.post(
        "/console/window", headers=HEADERS,
        json={"context_window": 120_000, "compact_at": 90_000, "idle_compact_after": 3600},
    )).json()["window"]
    assert (changed["window"], changed["set"]) == (120_000, 120_000)
    assert (changed["compact_at"], changed["compact_at_set"]) == (90_000, 90_000)
    assert (changed["idle_compact_after"], changed["idle_compact_after_set"]) == (3600.0, 3600.0)

    # One that is not named stays; ``null`` goes back to the setting.
    back = (await client.post("/console/window", headers=HEADERS, json={"idle_compact_after": None})).json()["window"]
    assert back["idle_compact_after_set"] is None and back["idle_compact_after"] == TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS
    assert back["set"] == 120_000 and back["compact_at_set"] == 90_000


async def test_a_value_out_of_range_changes_none_of_what_was_sent_with_it(console):
    client, _, _ = console
    refused = await client.post(
        "/console/window", headers=HEADERS, json={"context_window": 120_000, "idle_compact_after": 5},
    )
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "out_of_range"
    window = (await client.get("/console/window", headers=HEADERS)).json()["window"]
    assert window["set"] is None and window["idle_compact_after_set"] is None


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({}, "nothing_to_change"),
        ({"something": 1}, "nothing_to_change"),
        ({"context_window": "big"}, "bad_number"),
        ({"compact_at": True}, "bad_number"),
    ],
)
async def test_what_is_no_number_for_the_window_is_refused(console, payload, code):
    client, _, _ = console
    refused = await client.post("/console/window", headers=HEADERS, json=payload)
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == code


async def test_without_a_model_there_is_no_window_to_show_or_change(tmp_path):
    host = make_host(tmp_path, None, dsh=Installation())

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        assert (await client.get("/console/window", headers=HEADERS)).json() == {"success": True, "window": None}
        refused = await client.post("/console/window", headers=HEADERS, json={"compact_at": 90_000})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "no_model"
    await host.shutdown()


# ---------------------------------------------------------------------------
# Where things are
# ---------------------------------------------------------------------------


async def test_the_places_are_listed_with_what_they_hold_and_only_they_are_opened(console):
    client, host, opened = console
    space = host.paths.space().root
    (space / "memory").mkdir(parents=True)
    (space / "memory" / "note.md").write_text("12345", encoding="utf-8")
    (space / "AGENTS.md").write_text("123", encoding="utf-8")

    places = {place["key"]: place for place in (await client.get("/console/places", headers=HEADERS)).json()["places"]}
    assert list(places) == ["task_agents", "space", "dsh", "agents", "browser_profile", "browser_headless_profile", "worktrees", "account_backups"]
    assert places["space"] == {"key": "space", "path": str(space), "exists": True, "bytes": 8, "bytes_whole": True}
    assert places["dsh"]["exists"] is False and places["dsh"]["bytes"] is None

    assert (await client.post("/console/places/open", headers=HEADERS, json={"key": "space"})).json() == {"success": True}
    assert opened == [space]
    missing = await client.post("/console/places/open", headers=HEADERS, json={"key": "dsh"})
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "place_missing"
    # A path is not a key: nothing but the listed directories is shown.
    for key in (str(space.parent), "../", None, 3):
        refused = await client.post("/console/places/open", headers=HEADERS, json={"key": key})
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == "bad_place"
    assert opened == [space]


async def test_storage_routes_report_inventory_update_policy_open_and_clean(console):
    client, host, opened = console

    # Requires CSRF token like every other console route.
    denied = await client.get("/console/storage")
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "forbidden"

    # Populate one idle session work/ dir and one orphan worktree dir.
    sess = await host.ledger.create_session(name="clean-me", lanlan_name="Lan", project="_daily")
    await host.ledger.update_session(sess.id, status="idle")
    work_dir = host.paths.work_dir(sess.id, "_daily")
    work_dir.mkdir(parents=True)
    (work_dir / "temp.bin").write_bytes(b"a" * 256)
    orphan_wt = host.paths.worktree_dir("orph9999")
    orphan_wt.mkdir(parents=True)
    (orphan_wt / "blob.bin").write_bytes(b"b" * 512)

    overview = (await client.get("/console/storage", headers=HEADERS)).json()
    assert overview["success"] is True
    assert overview["total_bytes"] >= 768
    assert overview["reclaimable_bytes"] >= 768
    assert any(item["id"] == f"session:_daily/{sess.id}" for item in overview["work_dirs"])
    assert any(item["id"] == "orph9999" for item in overview["worktrees"])

    # Settings validation and update.
    for payload, code in (
        ({}, "nothing_to_change"),
        ({"auto_clean_work_dirs": "yes"}, "bad_flag"),
        ({"work_dir_kept_days": True}, "bad_number"),
        ({"work_dir_kept_days": "10"}, "bad_number"),
        ({"work_dir_kept_days": 0}, "out_of_range"),
        ({"worktree_kept_days": 400}, "out_of_range"),
    ):
        bad = await client.post("/console/storage/settings", headers=HEADERS, json=payload)
        assert bad.status_code == 400 and bad.json()["detail"]["code"] == code

    saved = (await client.post(
        "/console/storage/settings",
        headers=HEADERS,
        json={"auto_clean_work_dirs": False, "worktree_kept_days": 21},
    )).json()
    assert saved["success"] is True
    assert saved["settings"]["auto_clean_work_dirs"] is False
    assert saved["settings"]["worktree_kept_days"] == 21

    # Open by validated id works for work_dir and worktree; rejects bad kinds/traversal.
    assert (await client.post(
        "/console/storage/open", headers=HEADERS, json={"kind": "work_dir", "id": f"session:_daily/{sess.id}"}
    )).json() == {"success": True}
    assert (await client.post(
        "/console/storage/open", headers=HEADERS, json={"kind": "worktree", "id": "orph9999"}
    )).json() == {"success": True}
    assert opened == [work_dir, orphan_wt]

    assert (await client.post(
        "/console/storage/open", headers=HEADERS, json={"kind": "unknown", "id": "x"}
    )).status_code == 400
    assert (await client.post(
        "/console/storage/open", headers=HEADERS, json={"kind": "work_dir", "id": "session:../x/y"}
    )).status_code == 400

    # Clean work_dir, worktree, and transcripts endpoints + validation.
    assert (await client.post("/console/storage/work-dirs/clean", headers=HEADERS, json={"ids": []})).status_code == 400
    assert (await client.post("/console/storage/work-dirs/clean", headers=HEADERS, json={"ids": ["bad"]})).status_code == 400
    wd_clean = (await client.post(
        "/console/storage/work-dirs/clean", headers=HEADERS, json={"ids": [f"session:_daily/{sess.id}"]}
    )).json()
    assert wd_clean == {"success": True, "cleaned": [f"session:_daily/{sess.id}"], "freed_bytes": 256, "failed": []}
    assert not work_dir.exists()

    assert (await client.post("/console/storage/worktrees/clean", headers=HEADERS, json={"ids": ["../bad"]})).status_code == 400
    wt_clean = (await client.post(
        "/console/storage/worktrees/clean", headers=HEADERS, json={"ids": ["orph9999"]}
    )).json()
    assert wt_clean["success"] is True and wt_clean["cleaned"] == ["orph9999"]
    assert not orphan_wt.exists()

    assert (await client.post("/console/storage/transcripts/clean", headers=HEADERS, json={"mode": "bogus"})).status_code == 400
    tr_clean = (await client.post("/console/storage/transcripts/clean", headers=HEADERS, json={"mode": "expired"})).json()
    assert tr_clean == {"success": True, "cleaned": 0, "freed_bytes": 0, "skipped": 0}
    # What was handed over goes only by what the page was given of it.
    assert overview["handed"]["count"] == 0 and overview["handed"]["files"] == []
    for given in ({}, {"upto": 3}, {"ids": ["a"]}, {"upto": 3, "ids": []}, {"upto": True, "ids": ["a"]}, {"upto": -1, "ids": ["a"]}, {"upto": 3, "ids": [7]}):
        refused = await client.post("/console/storage/transcripts/clean", headers=HEADERS, json={"mode": "handed", **given})
        assert (refused.status_code, refused.json()["detail"]["code"]) == (400, "bad_ids")
    handed = (await client.post("/console/storage/transcripts/clean", headers=HEADERS, json={"mode": "handed", "upto": 3, "ids": ["a"]})).json()
    assert handed == {"success": True, "cleaned": 0, "freed_bytes": 0, "skipped": 0, "newer": 0}


def test_the_sizes_stop_being_added_up_when_their_time_is_over(tmp_path, monkeypatch):
    from app.agent_server import api_console

    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "file").write_text("x" * 10, encoding="utf-8")
    assert api_console._measure([tmp_path / "a", tmp_path / "missing", tmp_path / "b"], 30.0) == [
        (10, True), (None, True), (10, True),
    ]
    # With no time left, what there is of a directory is not passed off as its size.
    assert api_console._measure([tmp_path / "a"], -1.0) == [(0, False)]


def test_the_module_keeps_clear_of_the_agent_process():
    """It is imported by tests and by the agent process alike: nothing of that process at import."""
    source = (Path(__file__).resolve().parents[3] / "app" / "agent_server" / "api_console.py").read_text(encoding="utf-8")
    assert "api_shared" not in source and "from ._shared" not in source
    assert json.dumps("api_runtime") not in source


# ---------------------------------------------------------------------------
# The task agent space
# ---------------------------------------------------------------------------


async def test_the_rules_are_read_and_written_for_the_space_and_for_a_project_apart(console):
    client, host, _ = console
    assert (await client.get("/console/space/rules", headers=HEADERS)).json() == {"success": True, "text": ""}
    written = await client.put("/console/space/rules", headers=HEADERS, json={"text": "- answer in Chinese\n"})
    assert written.json()["text"] == "- answer in Chinese\n"
    await host.space.touch_project("ledger-tool")
    await client.put("/console/space/rules", headers=HEADERS, json={"text": "- use Decimal\n", "project": "ledger-tool"})

    assert await host.space.read_rules() == "- answer in Chinese\n"
    assert await host.space.read_rules("ledger-tool") == "- use Decimal\n"
    of_project = await client.get("/console/space/rules", headers=HEADERS, params={"project": "ledger-tool"})
    assert of_project.json()["text"] == "- use Decimal\n"


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"text": 3}, "bad_text"),
        ({}, "bad_text"),
        ({"text": "x", "project": ""}, "bad_name"),
        ({"text": "x", "project": 7}, "bad_name"),
        ({"text": "x", "project": "../outside"}, "bad_name"),
    ],
)
async def test_rules_that_are_no_text_or_name_no_project_are_refused(console, payload, code):
    client, host, _ = console
    refused = await client.put("/console/space/rules", headers=HEADERS, json=payload)
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == code
    assert await host.space.read_rules() == ""


async def test_an_entry_is_kept_listed_read_changed_and_removed(console):
    client, host, _ = console
    kept = await client.post(
        "/console/space/entries", headers=HEADERS,
        json={"title": "Python lives in D:/py312", "content": "Use D:/py312/python.exe.", "description": "where python is"},
    )
    entry = kept.json()["entry"]
    assert kept.status_code == 200 and entry["title"] == "Python lives in D:/py312" and entry["type"] == "lesson"

    listed = (await client.get("/console/space/entries", headers=HEADERS)).json()["entries"]
    assert [item["id"] for item in listed] == [entry["id"]] and listed[0]["content"] == ""
    read = (await client.get(f"/console/space/entries/{entry['id']}", headers=HEADERS)).json()["entry"]
    assert "D:/py312/python.exe" in read["content"]
    assert "Python lives in D:/py312" in (await client.get("/console/space/index", headers=HEADERS)).json()["text"]

    changed = await client.patch(
        f"/console/space/entries/{entry['id']}", headers=HEADERS, json={"title": "Where Python is", "kind": "reference"},
    )
    assert changed.json()["entry"]["title"] == "Where Python is" and changed.json()["entry"]["type"] == "reference"
    assert (await host.space.read_entry(entry["id"])).title == "Where Python is"

    assert (await client.delete(f"/console/space/entries/{entry['id']}", headers=HEADERS)).json() == {"success": True}
    assert (await client.get("/console/space/entries", headers=HEADERS)).json()["entries"] == []
    # What the user removed is remembered, so that it is not kept again.
    removed = (await client.get("/console/space/removed", headers=HEADERS)).json()["removed"]
    assert len(removed) == 1
    for request in (
        client.get(f"/console/space/entries/{entry['id']}", headers=HEADERS),
        client.patch(f"/console/space/entries/{entry['id']}", headers=HEADERS, json={"title": "again"}),
        client.delete(f"/console/space/entries/{entry['id']}", headers=HEADERS),
    ):
        gone = await request
        assert gone.status_code == 404 and gone.json()["detail"]["code"] == "no_entry"


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"title": "t"}, "bad_text"),
        ({"content": "c"}, "bad_text"),
        ({"title": "  ", "content": "c"}, "bad_text"),
        ({"title": "t", "content": "c", "kind": "skill"}, "bad_kind"),
        ({"title": "t", "content": "c", "project": ""}, "bad_name"),
        ({"title": "t", "content": "x" * 200_001}, "bad_text"),
    ],
)
async def test_an_entry_that_is_not_one_is_refused_and_nothing_is_kept(console, payload, code):
    client, host, _ = console
    refused = await client.post("/console/space/entries", headers=HEADERS, json=payload)
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == code
    assert await host.space.list_entries() == []


async def test_changing_an_entry_needs_something_to_change_and_a_title_that_says_something(console):
    client, host, _ = console
    entry, _new = await host.space.file_entry(None, title="A note", content="What it says.")
    for payload, code in (({}, "nothing_to_change"), ({"title": " "}, "bad_text"), ({"kind": "skill"}, "bad_kind")):
        refused = await client.patch(f"/console/space/entries/{entry.id}", headers=HEADERS, json=payload)
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == code
    assert (await host.space.read_entry(entry.id)).title == "A note"


async def test_projects_and_reviews_are_listed_and_what_is_not_there_is_said_to_be_missing(console):
    client, _, _ = console
    assert (await client.get("/console/space/projects", headers=HEADERS)).json() == {"success": True, "projects": []}
    assert (await client.get("/console/space/reviews", headers=HEADERS)).json() == {"success": True, "reviews": []}
    for request in (
        client.get("/console/space/reviews/c-missing", headers=HEADERS),
        client.delete("/console/space/reviews/c-missing", headers=HEADERS),
    ):
        missing = await request
        assert missing.status_code == 404 and missing.json()["detail"]["code"] == "no_review"


# ---------------------------------------------------------------------------
# How the user wants tasks done
# ---------------------------------------------------------------------------


async def test_a_preference_is_listed_changed_switched_off_and_forgotten(console):
    client, host, _ = console
    stated = await host.preferences.state("Tell me the result when it is done", kind="report", lanlan_name="Lan")
    listed = (await client.get("/console/preferences", headers=HEADERS)).json()["preferences"]
    assert [(item["id"], item["text"], item["active"], item["origin"]) for item in listed] == [
        (stated.id, "Tell me the result when it is done", True, "stated"),
    ]

    changed = await client.patch(
        f"/console/preferences/{stated.id}", headers=HEADERS, json={"text": "Report in one line", "active": False},
    )
    preference = changed.json()["preference"]
    assert (preference["text"], preference["active"], preference["origin"]) == ("Report in one line", False, "console")
    assert [item.text for item in await host.preferences.list(active_only=True)] == []

    for payload, code in (({}, "nothing_to_change"), ({"active": "no"}, "bad_flag"), ({"text": "  "}, "bad_text")):
        refused = await client.patch(f"/console/preferences/{stated.id}", headers=HEADERS, json=payload)
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == code

    assert (await client.delete(f"/console/preferences/{stated.id}", headers=HEADERS)).json() == {"success": True}
    assert await host.preferences.list() == []
    for request in (
        client.patch(f"/console/preferences/{stated.id}", headers=HEADERS, json={"active": True}),
        client.delete(f"/console/preferences/{stated.id}", headers=HEADERS),
    ):
        gone = await request
        assert gone.status_code == 404 and gone.json()["detail"]["code"] == "no_preference"


# ---------------------------------------------------------------------------
# The switches and the browser settings of the agent process
# ---------------------------------------------------------------------------


async def test_a_host_on_its_own_has_no_switches_to_show(console):
    client, _, _ = console
    for request in (
        client.get("/console/switches", headers=HEADERS),
        client.get("/console/browser", headers=HEADERS),
        client.post("/console/browser", headers=HEADERS, json={"mode": "attach"}),
    ):
        missing = await request
        assert missing.status_code == 404 and missing.json()["detail"]["code"] == "no_switches"


async def test_the_switches_and_the_browser_settings_are_those_the_agent_process_gives(tmp_path):
    from fastapi import HTTPException

    host = make_host(tmp_path, None, dsh=Installation())
    written: list[dict[str, Any]] = []

    async def get_host() -> Any:
        return host

    async def switches() -> dict[str, Any]:
        return {"enabled": True, "flags": {"browser_use_enabled": True}, "capabilities": {"browser_use": {"ready": True}}}

    async def read_browser() -> dict[str, Any]:
        return {"settings": {"mode": "own_profile"}, "modes": ["own_profile", "attach"], "browsers": []}

    async def write_browser(payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("mode") not in ("own_profile", "attach"):
            raise HTTPException(400, "unknown mode")
        written.append(payload)
        return {"success": True, "settings": {"mode": payload["mode"]}, "modes": ["own_profile", "attach"], "browsers": []}

    app = FastAPI()
    app.include_router(build_console_router(
        get_host, lambda: TOKEN, switches=switches, read_browser=read_browser, write_browser=write_browser,
    ))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        assert (await client.get("/console/switches")).status_code == 403
        seen = (await client.get("/console/switches", headers=HEADERS)).json()
        assert seen == {"success": True, "switches": {
            "enabled": True, "flags": {"browser_use_enabled": True}, "capabilities": {"browser_use": {"ready": True}},
        }}
        browser = (await client.get("/console/browser", headers=HEADERS)).json()
        assert browser["success"] is True and browser["settings"] == {"mode": "own_profile"}

        changed = await client.post("/console/browser", headers=HEADERS, json={"mode": "attach"})
        assert changed.json()["settings"] == {"mode": "attach"} and written == [{"mode": "attach"}]
        # What the agent process refuses comes back with a code and its reason.
        refused = await client.post("/console/browser", headers=HEADERS, json={"mode": "incognito"})
        assert refused.status_code == 400
        assert refused.json()["detail"] == {"code": "bad_browser_setting", "message": "unknown mode"}
        assert written == [{"mode": "attach"}]
    await host.shutdown()


async def test_summing_up_idle_sessions_is_switched_off_and_on_from_the_page(console):
    client, host, _ = console
    assert (await client.get("/console/window", headers=HEADERS)).json()["window"]["idle_compact_on"] is True
    off = (await client.post("/console/window", headers=HEADERS, json={"idle_compact_on": False})).json()["window"]
    assert off["idle_compact_on"] is False
    model = await a_model()
    assert await host.model_capabilities.idle_compact_on(model["base_url"], model["model"]) is False
    # With the time, in one go; and a time that is refused leaves the switch as it was.
    refused = await client.post(
        "/console/window", headers=HEADERS, json={"idle_compact_on": True, "idle_compact_after": 5},
    )
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "out_of_range"
    assert (await client.get("/console/window", headers=HEADERS)).json()["window"]["idle_compact_on"] is False
    on = (await client.post(
        "/console/window", headers=HEADERS, json={"idle_compact_on": True, "idle_compact_after": 7200},
    )).json()["window"]
    assert (on["idle_compact_on"], on["idle_compact_after_set"]) == (True, 7200.0)
    for not_a_switch in ("off", 0, None):
        bad = await client.post("/console/window", headers=HEADERS, json={"idle_compact_on": not_a_switch})
        assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_flag"


async def test_the_page_changes_where_a_project_works_and_is_told_why_when_it_cannot(console, tmp_path, monkeypatch):
    client, host, _ = console
    await host.space.touch_project("Ledger tool")
    elsewhere = tmp_path.parent / f"{tmp_path.name}-code"
    elsewhere.mkdir()

    changed = await client.post(
        "/console/space/projects/workdir", headers=HEADERS, json={"project": "Ledger tool", "workdir": str(elsewhere)},
    )
    assert changed.status_code == 200 and changed.json()["project"]["workdir"] == str(elsewhere)
    assert (await host.space.get_project("Ledger tool")).workdir == str(elsewhere)

    for payload, status, code in (
        ({"project": "Ledger tool", "workdir": "relative/path"}, 400, "not_absolute"),
        ({"project": "Ledger tool", "workdir": str(tmp_path / "missing")}, 400, "not_a_directory"),
        ({"project": "Ledger tool", "workdir": str(host.paths.root().parent)}, 400, "host_directory"),
        ({"project": "Ledger tool", "workdir": 3}, 400, "bad_name"),
        ({"workdir": str(elsewhere)}, 400, "bad_name"),
        ({"project": "../outside", "workdir": str(elsewhere)}, 400, "bad_name"),
        ({"project": "No such project", "workdir": str(elsewhere)}, 404, "no_project"),
    ):
        refused = await client.post("/console/space/projects/workdir", headers=HEADERS, json=payload)
        assert (refused.status_code, refused.json()["detail"]["code"]) == (status, code), payload
    assert (await host.space.get_project("Ledger tool")).workdir == str(elsewhere)

    async def at_work(project: str, lanlan_name: Any = None) -> str:
        return "at_work"

    monkeypatch.setattr(host, "_project_busy", at_work)
    again = tmp_path.parent / f"{tmp_path.name}-again"
    again.mkdir()
    busy = await client.post(
        "/console/space/projects/workdir", headers=HEADERS, json={"project": "Ledger tool", "workdir": str(again)},
    )
    assert busy.status_code == 409 and busy.json()["detail"] == {"code": "project_busy", "reason": "at_work"}
    assert (await host.space.get_project("Ledger tool")).workdir == str(elsewhere)


async def test_the_dialog_for_choosing_a_folder_gives_what_was_chosen_and_changes_nothing(tmp_path):
    host = make_host(tmp_path, None, dsh=Installation())
    await host.space.touch_project("Ledger tool", workdir=str(tmp_path))
    asked: list[str] = []
    answer: list[Any] = [str(tmp_path / "code")]

    def pick(start: str) -> str | None:
        asked.append(start)
        if isinstance(answer[0], Exception):
            raise answer[0]
        return answer[0]

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN, pick_directory=pick))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        assert (await client.post("/console/space/pick-directory")).status_code == 403
        chosen = await client.post("/console/space/pick-directory", headers=HEADERS, json={"start": str(tmp_path)})
        assert chosen.json() == {"success": True, "path": str(tmp_path / "code")} and asked == [str(tmp_path)]
        # Closed without choosing; and a start that is no path is not passed on as one.
        answer[0] = None
        closed = await client.post("/console/space/pick-directory", headers=HEADERS, json={"start": 3})
        assert closed.json() == {"success": True, "cancelled": True} and asked[-1] == ""
        answer[0] = RuntimeError("no dialog on this machine")
        failed = await client.post("/console/space/pick-directory", headers=HEADERS)
        assert failed.status_code == 500 and failed.json()["detail"] == {"code": "picker_unavailable"}
    assert (await host.space.get_project("Ledger tool")).workdir == str(tmp_path)
    await host.shutdown()


# ---------------------------------------------------------------------------
# The task agents at a glance, making one, talking to one
# ---------------------------------------------------------------------------


@pytest.fixture
async def familiars(tmp_path: Path) -> Any:
    """``(client, host)`` over a host whose summary model fills in forms, with a character the user is with."""
    from tests.unit.nekopower.host_fakes import fake_model
    from tests.unit.nekopower.test_host_board import DraftLLM

    host = make_host(tmp_path, None, dsh=Installation(), task_agent_model=fake_model, decision_llm=DraftLLM())

    async def get_host() -> Any:
        return host

    async def character() -> str | None:
        return "Lan"

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN, character=character))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        yield client, host
    await host.shutdown()


async def test_a_task_agent_is_made_with_what_the_user_filled_in_and_shows_on_the_board(familiars, tmp_path):
    client, host = familiars
    assert (await client.get("/console/board")).status_code == 403
    empty = (await client.get("/console/board", headers=HEADERS)).json()
    assert empty["success"] is True and empty["projects"] == [] and empty["loose"] == []
    names = [item["name"] for item in (await client.get("/console/templates", headers=HEADERS)).json()["templates"]]
    assert "boss" in names and "scout" in names

    code = tmp_path.parent / f"{tmp_path.name}-ledger"
    code.mkdir()
    made = await client.post("/console/familiars", headers=HEADERS, json={
        "name": "Ledger tool", "preset": "boss", "title": "Keeper of the books",
        "duty": "Keeps the ledger tool working", "description": "A small bookkeeping program",
        "workdir": str(code), "rules": "- Use Decimal for money.\n",
    })
    assert made.status_code == 200, made.text
    body = made.json()
    assert body["project"]["name"] == "Ledger tool" and body["project"]["workdir"] == str(code)

    project = await host.space.get_project("Ledger tool")
    assert (project.description, project.description_by, project.commissions) == ("A small bookkeeping program", "user", 0)
    assert await host.space.read_rules("Ledger tool") == "- Use Decimal for money.\n"
    session = await host.ledger.get_session(body["session_id"])
    assert (session.kind, session.lanlan_name, session.project, session.workdir) == ("project", "Lan", "Ledger tool", str(code))
    assert (session.preset, session.title, session.title_by, session.duty, session.duty_by) == (
        "boss", "Keeper of the books", "user", "Keeps the ledger tool working", "user",
    )

    board = (await client.get("/console/board", headers=HEADERS)).json()
    (shown,) = board["projects"]
    (card,) = shown["members"]
    assert (shown["name"], card["id"], card["leader"], card["title"], card["state"]) == (
        "Ledger tool", body["session_id"], True, "Keeper of the books", "asleep",
    )
    # Nothing was started for it.
    assert card["commission"] is None
    unchanged = (await client.get("/console/board", headers=HEADERS, params={"known_revision": board["revision"]})).json()
    assert unchanged == {"success": True, "revision": board["revision"], "unchanged": True}
    of_one = (await client.get("/console/board", headers=HEADERS, params={"project": "Ledger tool"})).json()
    assert [item["name"] for item in of_one["projects"]] == ["Ledger tool"]


async def test_a_task_agent_made_with_no_preset_named_does_the_work_itself(familiars):
    client, host = familiars
    made = await client.post("/console/familiars", headers=HEADERS, json={"name": "Garden"})
    assert made.status_code == 200, made.text
    session = await host.ledger.get_session(made.json()["session_id"])
    # A worker of the project, not a boss that only hands work on.
    assert (session.preset, session.kind, session.project) == ("general", "line", "Garden")
    (card,) = (await client.get("/console/board", headers=HEADERS)).json()["projects"][0]["members"]
    assert (card["preset"], card["leader"]) == ("general", False)


async def test_a_task_agent_is_not_made_of_what_will_not_do_and_nothing_is_left_behind(familiars, tmp_path):
    client, host = familiars
    await host.space.touch_project("Taken")
    for payload, code in (
        ({"name": "taken"}, "name_taken"),
        ({"name": "Taken"}, "name_taken"),
        ({"name": ""}, "bad_name"),
        ({"name": "../outside"}, "bad_name"),
        ({"name": "_daily"}, "bad_name"),
        # The host's own names begin so, in whatever case the file system takes them for.
        ({"name": "_Daily"}, "bad_name"),
        ({"name": "_anything"}, "bad_name"),
        # Compared as commissions are filed: white space and case tell no two projects apart.
        ({"name": "Ta ken"}, "name_taken"),
        ({"name": "T A K E N"}, "name_taken"),
        ({"name": "New one", "preset": "wizard"}, "bad_preset"),
        ({"name": "New one", "workdir": "relative"}, "not_absolute"),
        ({"name": "New one", "workdir": str(tmp_path / "missing")}, "not_a_directory"),
        ({"name": "New one", "workdir": str(host.paths.root().parent)}, "host_directory"),
        ({"name": "New one", "workdir": 3}, "bad_text"),
        ({"name": "New one", "duty": 3}, "bad_text"),
    ):
        refused = await client.post("/console/familiars", headers=HEADERS, json=payload)
        assert (refused.status_code, refused.json()["detail"]["code"]) == (400, code), payload
    assert [project.name for project in await host.space.list_projects()] == ["Taken"]
    assert await host.ledger.find_sessions() == []


async def test_without_a_character_to_make_it_for_no_task_agent_is_made(tmp_path):
    host = make_host(tmp_path, None, dsh=Installation())

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        refused = await client.post("/console/familiars", headers=HEADERS, json={"name": "New one"})
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == "no_character"
        # Named by the page, it is made for that character.
        made = await client.post("/console/familiars", headers=HEADERS, json={"name": "New one", "lanlan_name": "Mei"})
        assert made.status_code == 200
        assert (await host.ledger.get_session(made.json()["session_id"])).lanlan_name == "Mei"
    await host.shutdown()


async def test_the_form_of_a_new_task_agent_is_filled_in_and_a_failure_says_which(familiars):
    from tests.unit.nekopower.test_host_board import FORM

    client, host = familiars
    host._decision_llm.answer = dict(FORM)
    filled = await client.post("/console/familiars/draft", headers=HEADERS, json={"text": "a task agent for the monthly reports"})
    assert filled.status_code == 200 and filled.json()["draft"] == {**FORM, "preset": "general"}
    assert len(host._decision_llm.calls) == 1
    # Nothing was made by filling it in.
    assert await host.space.list_projects() == [] and await host.ledger.find_sessions() == []

    empty = await client.post("/console/familiars/draft", headers=HEADERS, json={"text": "   "})
    assert empty.status_code == 400 and empty.json()["detail"] == {"code": "draft_failed", "reason": "empty"}
    assert len(host._decision_llm.calls) == 1
    host._decision_llm.answer = RuntimeError("the model is away")
    failed = await client.post("/console/familiars/draft", headers=HEADERS, json={"text": "a task agent for the reports"})
    assert failed.status_code == 502 and failed.json()["detail"]["code"] == "draft_failed"
    assert failed.json()["detail"]["reason"] in ("failed", "timeout", "unreadable", "incomplete", "no_model")
    for payload in ({}, {"text": 3}, {"text": "x", "workdir": 3}):
        bad = await client.post("/console/familiars/draft", headers=HEADERS, json=payload)
        assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_text"


async def test_the_user_changes_what_kind_of_task_agent_a_session_is(familiars, tmp_path):
    client, host = familiars
    session_id = (await client.post("/console/familiars", headers=HEADERS, json={"name": "Ledger tool"})).json()["session_id"]

    async def change(target: str, payload: Any) -> Any:
        return await client.post(f"/console/familiars/{target}/duty", headers=HEADERS, json=payload)

    changed = await change(session_id, {"preset": " scout "})
    assert changed.status_code == 200 and changed.json() == {
        "success": True, "session_id": session_id, "preset": "scout", "was": "general", "seat": "",
        "changed": True, "widened": False, "at_work": False,
    }
    assert (await host.ledger.get_session(session_id)).preset == "scout"
    # Back to one that changes files: the user says so here, and nobody is asked.
    back = (await change(session_id, {"preset": "general"})).json()
    assert (back["preset"], back["widened"], back["changed"]) == ("general", True, True)

    for payload, code in (({}, "bad_text"), ({"preset": 3}, "bad_text"), ({"preset": " "}, "bad_preset"),
                          ({"preset": "boss"}, "bad_preset"), ({"preset": "no-such-preset"}, "bad_preset")):
        refused = await change(session_id, payload)
        assert (refused.status_code, refused.json()["detail"]["code"]) == (400, code)
    missing = await change("no-such-session", {"preset": "scout"})
    assert (missing.status_code, missing.json()["detail"]["code"]) == (404, "no_familiar")
    # A project's leader is not made a member by its preset.
    leader = (await client.post("/console/familiars", headers=HEADERS, json={"name": "Shop site", "preset": "boss"})).json()
    led = await change(leader["session_id"], {"preset": "scout"})
    assert (led.status_code, led.json()["detail"]["code"]) == (400, "not_changeable")
    # Work of it waits in a git worktree: it is not made one that cannot land it.
    left = tmp_path / "left"
    await host.ledger.add_tree(
        id="left", session_id=session_id, project="Ledger tool", project_dir=str(tmp_path), path=str(left),
        workdir=str(left), state="unlanded",
    )
    waits = await change(session_id, {"preset": "scout"})
    assert (waits.status_code, waits.json()["detail"]["code"]) == (409, "tree_not_landed")
    assert (await host.ledger.get_session(session_id)).preset == "general"


async def test_the_user_writes_a_card_and_a_project_description_which_stay_the_users(familiars):
    client, host = familiars
    made = (await client.post("/console/familiars", headers=HEADERS, json={"name": "Ledger tool"})).json()
    session_id = made["session_id"]

    written = await client.patch(
        f"/console/familiars/{session_id}/card", headers=HEADERS, json={"title": "Bookkeeper", "summary": "Set up, nothing done yet."},
    )
    assert written.status_code == 200 and sorted(written.json()["written"]) == ["summary", "title"]
    session = await host.ledger.get_session(session_id)
    assert (session.title, session.title_by, session.summary, session.summary_by) == (
        "Bookkeeper", "user", "Set up, nothing done yet.", "user",
    )
    # A review does not write over what the user wrote.
    _same, by_review = await host.ledger.write_card(session_id, by="review", title="Something else")
    assert by_review == () and (await host.ledger.get_session(session_id)).title == "Bookkeeper"

    assert (await client.patch(f"/console/familiars/{session_id}/card", headers=HEADERS, json={})).json()["detail"]["code"] == "nothing_to_change"
    missing = await client.patch("/console/familiars/no-such-session/card", headers=HEADERS, json={"title": "x"})
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "no_familiar"

    described = await client.post(
        "/console/space/projects/description", headers=HEADERS, json={"project": "Ledger tool", "description": "Keeps the books"},
    )
    assert described.json()["project"]["description"] == "Keeps the books"
    assert (await host.space.get_project("Ledger tool")).description_by == "user"
    for payload, status, code in (
        ({"project": "Ledger tool", "description": "  "}, 400, "bad_text"),
        ({"description": "x"}, 400, "bad_text"),
        ({"project": "No such project", "description": "x"}, 404, "no_project"),
    ):
        refused = await client.post("/console/space/projects/description", headers=HEADERS, json=payload)
        assert (refused.status_code, refused.json()["detail"]["code"]) == (status, code), payload


async def test_the_user_talks_to_a_task_agent_at_work_and_stops_it(tmp_path):
    from tests.unit.nekopower.fakes import ScriptedLLM
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, scripted_runtime, wait_status
    from tests.unit.nekopower.test_host_session_features import _gate, _report

    release, wait = _gate()
    model = ScriptedLLM([[wait, *_report("ready", "sorted")], _report("ready", "sorted again")])
    host = make_host(
        tmp_path, None, dsh=Installation(), task_agent_model=fake_model, decision_llm=FakeDecisionLLM(),
        runtime_factory=scripted_runtime(lambda spec: model),
    )

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        receipt = await host.dispatch("sort the photos by year", lanlan_name="Lan", lang="en")
        commission = receipt.commissions[0]
        await wait_status(host, commission.id, "working")

        assert (await client.post(f"/console/commissions/{commission.id}/tell", headers={}, json={"text": "x"})).status_code == 403
        told = await client.post(f"/console/commissions/{commission.id}/tell", headers=HEADERS, json={"text": "by month, please"})
        assert told.json() == {"success": True}
        for payload in ({}, {"text": "  "}, {"text": 3}):
            bad = await client.post(f"/console/commissions/{commission.id}/tell", headers=HEADERS, json=payload)
            assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_text"
        # It asked nothing: an answer is not taken, and one that says nothing is not sent on.
        unasked = await client.post(f"/console/commissions/{commission.id}/answer", headers=HEADERS, json={"text": "yes"})
        assert unasked.status_code == 409 and unasked.json()["detail"]["code"] == "not_taken"
        for payload in ({}, {"text": " "}, {"choice": 3}):
            bad = await client.post(f"/console/commissions/{commission.id}/answer", headers=HEADERS, json=payload)
            assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_text"

        stopped = await client.post(f"/console/commissions/{commission.id}/stop", headers=HEADERS)
        assert stopped.status_code == 200 and stopped.json()["status"] == "cancelled"
        release.set()
        assert (await host.ledger.get(commission.id)).status == "cancelled"
        # Over: nothing takes a sentence any more; and one that never was is said to be missing.
        late = await client.post(f"/console/commissions/{commission.id}/tell", headers=HEADERS, json={"text": "still there?"})
        assert late.status_code == 409 and late.json()["detail"]["code"] == "not_taken"
        missing = await client.post("/console/commissions/no-such-commission/stop", headers=HEADERS)
        assert missing.status_code == 404 and missing.json()["detail"]["code"] == "no_commission"
    await host.shutdown()


async def test_settings_read_for_one_model_are_not_written_to_another(console):
    client, _, _ = console
    shown = (await client.get("/console/window", headers=HEADERS)).json()["window"]
    assert shown["id"] and "models.test" not in shown["id"]
    same = await client.post("/console/window", headers=HEADERS, json={"model_id": shown["id"], "compact_at": 80_000})
    assert same.status_code == 200 and same.json()["window"]["compact_at_set"] == 80_000

    # The page was opened while another model was configured: what it shows is not this model's.
    # A model of the same name at another address is another model as well.
    async def elsewhere() -> dict[str, Any]:
        return {"model": "agent-model", "base_url": "http://other.test/v1", "api_key": "k"}

    host = (console)[1]
    host._task_agent_model = elsewhere
    moved = await client.post("/console/window", headers=HEADERS, json={"model_id": shown["id"], "compact_at": 60_000})
    assert moved.status_code == 409 and moved.json()["detail"]["code"] == "stale"
    assert (await client.get("/console/window", headers=HEADERS)).json()["window"]["compact_at_set"] is None
    host._task_agent_model = a_model
    other = await client.post(
        "/console/window", headers=HEADERS,
        json={"model_id": "0123456789abcdef", "compact_at": 70_000, "idle_compact_on": False},
    )
    assert other.status_code == 409
    assert other.json()["detail"]["code"] == "stale" and other.json()["detail"]["model"] == "agent-model"
    window = (await client.get("/console/window", headers=HEADERS)).json()["window"]
    assert window["compact_at_set"] == 80_000 and window["idle_compact_on"] is True

    for model in (3, ""):
        bad = await client.post("/console/window", headers=HEADERS, json={"model_id": model, "compact_at": 60_000})
        assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_name"
    assert (await client.get("/console/window", headers=HEADERS)).json()["window"]["compact_at_set"] == 80_000


async def test_the_rules_and_the_index_of_an_archived_project_are_read_where_it_was_archived(console):
    client, host, _ = console
    await host.space.touch_project("ledger-tool")
    await client.put("/console/space/rules", headers=HEADERS, json={"text": "- the old rules\n", "project": "ledger-tool"})
    kept = await client.post("/console/space/entries", headers=HEADERS, json={
        "title": "Money is kept as Decimal", "content": "Floats lose cents.", "project": "ledger-tool",
    })
    assert kept.status_code == 200, kept.text
    archived = await host.space.archive_project("ledger-tool", summary="done")
    assert archived is not None and archived.archive_year
    # A project of the same name was begun after it.
    await host.space.touch_project("ledger-tool")
    await client.put("/console/space/rules", headers=HEADERS, json={"text": "- the new rules\n", "project": "ledger-tool"})

    old = {"project": archived.directory or archived.name, "archive_year": archived.archive_year}
    assert (await client.get("/console/space/rules", headers=HEADERS, params=old)).json()["text"] == "- the old rules\n"
    assert "Money is kept as Decimal" in (await client.get("/console/space/index", headers=HEADERS, params=old)).json()["text"]
    new = {"project": "ledger-tool"}
    assert (await client.get("/console/space/rules", headers=HEADERS, params=new)).json()["text"] == "- the new rules\n"
    assert "Money is kept as Decimal" not in (await client.get("/console/space/index", headers=HEADERS, params=new)).json()["text"]
    # A year without a project names nothing.
    nothing = await client.get("/console/space/rules", headers=HEADERS, params={"archive_year": archived.archive_year})
    assert nothing.status_code == 400


async def test_of_two_task_agents_asked_for_at_once_under_one_name_one_is_made(familiars):
    client, host = familiars

    def ask(rules: str) -> Any:
        return client.post("/console/familiars", headers=HEADERS, json={"name": "Ledger tool", "preset": "boss", "rules": rules})

    first, second = await asyncio.gather(ask("- of the first\n"), ask("- of the second\n"))
    assert sorted([first.status_code, second.status_code]) == [200, 400]
    made, refused = (first, second) if first.status_code == 200 else (second, first)
    assert refused.json()["detail"]["code"] == "name_taken"
    # What the one that was refused sent is nowhere.
    assert await host.space.read_rules("Ledger tool") == ("- of the first\n" if made is first else "- of the second\n")
    assert len([project for project in await host.space.list_projects() if project.name == "Ledger tool"]) == 1


async def test_nothing_is_written_for_a_project_that_is_not_there(console):
    client, host, _ = console
    for name in ("never-begun", "ledger-tool"):
        if name == "ledger-tool":
            # Archived: it is not there to be written for, and writing must not begin another of its name.
            await host.space.touch_project(name)
            assert await host.space.archive_project(name, summary="done") is not None
        rules = await client.put("/console/space/rules", headers=HEADERS, json={"text": "- x\n", "project": name})
        entry = await client.post(
            "/console/space/entries", headers=HEADERS, json={"title": "A note", "content": "Kept.", "project": name},
        )
        for refused in (rules, entry):
            assert refused.status_code == 404 and refused.json()["detail"]["code"] == "no_project", name
    assert [project.name for project in await host.space.list_projects(include_archived=False)] == []
    assert not host.paths.space().project_dir("never-begun").exists()


@pytest.mark.parametrize("name", ["context_window", "compact_at", "idle_compact_after"])
async def test_a_number_beyond_any_setting_is_out_of_range_and_no_error_of_the_server(console, name):
    client, _, _ = console
    refused = await client.post(
        "/console/window", headers={**HEADERS, "Content-Type": "application/json"}, content=json.dumps({name: 10**400}),
    )
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "out_of_range"
    window = (await client.get("/console/window", headers=HEADERS)).json()["window"]
    assert window["set"] is None and window["compact_at_set"] is None and window["idle_compact_after_set"] is None


async def test_a_refused_change_leaves_what_the_user_was_told_about_the_model_as_it_was(console):
    client, host, _ = console
    store = host.model_capabilities
    assert await store.note_context_window("http://models.test/v1", "agent-model", 131_072) is True
    assert await store.claim_window_reminder("http://models.test/v1", "agent-model") == 131_072
    await store.confirm_window_reminder("http://models.test/v1", "agent-model", 131_072)
    assert (await client.get("/console/window", headers=HEADERS)).json()["window"]["reminded"] == 131_072

    refused = await client.post("/console/window", headers=HEADERS, json={"context_window": 200_000, "compact_at": 5})
    assert refused.status_code == 400
    window = (await client.get("/console/window", headers=HEADERS)).json()["window"]
    # Neither was set, and the note that the model takes less than was assumed is still there.
    assert window["set"] is None and window["compact_at_set"] is None and window["reminded"] == 131_072


async def test_a_draft_looks_only_into_a_directory_a_task_agent_could_be_given(familiars, tmp_path):
    client, host = familiars
    for workdir, code in (
        ("relative", "not_absolute"),
        (str(tmp_path / "a") + "\x00b", "not_absolute"),
        (str(tmp_path / "missing"), "not_a_directory"),
        (str(host.paths.root().parent), "host_directory"),
    ):
        refused = await client.post("/console/familiars/draft", headers=HEADERS, json={"text": "a helper", "workdir": workdir})
        assert (refused.status_code, refused.json()["detail"]["code"]) == (400, code), workdir


@pytest.mark.parametrize("identifier", ["99999999999999999999", "0", "-3"])
async def test_a_preference_numbered_beyond_any_row_is_none(console, identifier):
    client, _, _ = console
    changed = await client.patch(f"/console/preferences/{identifier}", headers=HEADERS, json={"text": "x"})
    removed = await client.delete(f"/console/preferences/{identifier}", headers=HEADERS)
    for refused in (changed, removed):
        assert refused.status_code == 404 and refused.json()["detail"]["code"] == "no_preference"


async def test_the_reviews_of_an_archived_project_are_not_those_of_the_one_begun_after_it(console):
    from .test_host_space import _commission

    client, host, _ = console
    await host.space.touch_project("ledger-tool")
    await host.space.write_review("ledger-tool", _commission(id="of-the-old"), "The old one.")
    archived = await host.space.archive_project("ledger-tool", summary="done")
    assert archived is not None
    await host.space.touch_project("ledger-tool")
    await host.space.write_review("ledger-tool", _commission(id="of-the-new"), "The new one.")

    async def listed(**params: str) -> list[str]:
        answer = await client.get("/console/space/reviews", headers=HEADERS, params=params)
        return [review["commission_id"] for review in answer.json()["reviews"]]

    assert await listed(project="ledger-tool") == ["of-the-new"]
    assert await listed(project="ledger-tool", archive_year=archived.archive_year) == ["of-the-old"]
    assert sorted(await listed()) == ["of-the-new", "of-the-old"]


async def test_rules_are_not_written_for_an_archived_project_nor_beside_one(console):
    client, host, _ = console
    await host.space.touch_project("ledger-tool")
    await host.space.write_rules("- the old rules\n", "ledger-tool")
    archived = await host.space.archive_project("ledger-tool", summary="done")
    assert archived is not None
    # Named by its year, it is refused: what is archived is shown as it was.
    refused = await client.put("/console/space/rules", headers=HEADERS, json={
        "text": "- new\n", "project": archived.directory or archived.name, "archive_year": archived.archive_year,
    })
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "space_refused"
    assert [project.name for project in await host.space.list_projects(include_archived=False)] == []

    # Archived between the page's look and the write: brought back, not begun anew beside the archived one.
    await host.space.write_rules("- written a moment later\n", "ledger-tool")
    projects = await host.space.list_projects()
    assert [(project.name, project.archive_year) for project in projects] == [("ledger-tool", None)]
    assert await host.space.read_rules("ledger-tool") == "- written a moment later\n"


async def test_what_the_user_left_empty_of_a_new_task_agent_is_filled_in_by_its_first_review(familiars):
    """A line the form left empty was not emptied by the user: it is nobody's until something writes it."""
    client, host = familiars
    made = await client.post("/console/familiars", headers=HEADERS, json={"name": "Ledger tool", "duty": "Keeps the books"})
    assert made.status_code == 200, made.text
    session_id = made.json()["session_id"]
    session = await host.ledger.get_session(session_id)
    assert (session.title, session.title_by, session.duty, session.duty_by) == ("", "", "Keeps the books", "user")

    _, written = await host.ledger.write_card(session_id, by="review", title="Keeper of the books", duty="Something else")
    assert written == ("title",)
    session = await host.ledger.get_session(session_id)
    assert (session.title, session.title_by, session.duty, session.duty_by) == ("Keeper of the books", "review", "Keeps the books", "user")


async def test_where_a_project_works_is_not_changed_by_a_service_that_is_going_down(console, tmp_path):
    client, host, _ = console
    await host.space.touch_project("ledger-tool")
    elsewhere = tmp_path.parent / f"{tmp_path.name}-elsewhere"
    elsewhere.mkdir()
    await host.shutdown()
    refused = await client.post(
        "/console/space/projects/workdir", headers=HEADERS, json={"project": "ledger-tool", "workdir": str(elsewhere)},
    )
    # Told as a service that is not there to answer, not as an error of the server.
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "agent_unreachable"


async def test_where_a_project_works_is_not_changed_while_its_record_cannot_be_read(console, tmp_path):
    """Nothing is moved for a change that cannot be recorded: its sessions stay where they were."""
    client, host, _ = console
    old = tmp_path.parent / f"{tmp_path.name}-old"
    new = tmp_path.parent / f"{tmp_path.name}-new"
    old.mkdir()
    new.mkdir()
    await host.space.touch_project("ledger-tool", workdir=str(old))
    session, _ = await host.ledger.project_session("Lan", "ledger-tool", workdir=str(old))
    # Changed by hand, and no longer what the host writes.
    (host.paths.space().project_dir("ledger-tool") / "project.json").write_text("{ not json", encoding="utf-8")

    refused = await client.post(
        "/console/space/projects/workdir", headers=HEADERS, json={"project": "ledger-tool", "workdir": str(new)},
    )
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "space_refused"
    assert (await host.ledger.get_session(session.id)).workdir == str(old)
    assert (host.paths.space().project_dir("ledger-tool") / "project.json").read_text(encoding="utf-8") == "{ not json"


async def test_stray_topics_are_discoverable_and_editable_via_console_without_polluting_projects(console):
    """Stray topics are enumerated via /console/space/stray-topics while /space/projects stays named-only."""
    from nekopower.host.paths import DEFAULT_PROJECT, stray_scope

    client, host, _ = console
    assert (await client.get("/console/space/stray-topics", headers=HEADERS)).json() == {"success": True, "topics": []}

    c_gen, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="General tip",
        dispatch_text="general tip",
        user_text="tip",
        source="dispatch",
        route="task_agent",
        project=None,
    )
    c_py, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="Python tip",
        dispatch_text="python tip",
        user_text="py",
        source="dispatch",
        route="task_agent",
        project=None,
    )
    await host.space.submit(
        c_gen,
        {"title": "General tip", "content": "Keep notes short.", "kind": "lesson", "confidence": "observed"},
    )
    await host.space.submit(
        c_py,
        {
            "title": "Use uv run",
            "content": "Run pytest via uv run.",
            "kind": "lesson",
            "confidence": "observed",
            "topic": "python",
        },
    )
    await host.space.write_review(DEFAULT_PROJECT, c_gen, "General review notes.", entries=("_daily/general-tip",))
    await host.space.write_review(stray_scope("python"), c_py, "Python review notes.", entries=("stray:python/use-uv-run",))

    # Named projects list remains empty so project management flows are unaffected.
    assert (await client.get("/console/space/projects", headers=HEADERS)).json() == {"success": True, "projects": []}

    topics_resp = (await client.get("/console/space/stray-topics", headers=HEADERS)).json()
    assert topics_resp["success"] is True
    topics = topics_resp["topics"]
    assert [item["scope"] for item in topics] == ["stray:_general", "stray:python"]
    assert all(item["entries"] == 1 and item["reviews"] == 1 for item in topics)

    # Full console inspect/confirm/edit/delete/review lifecycle works for both _general and named topics.
    for scope_name, entry_id in (("stray:_general", "general-tip"), (stray_scope("python"), "use-uv-run")):
        listed = (await client.get("/console/space/entries", headers=HEADERS, params={"project": scope_name})).json()
        assert [e["id"] for e in listed["entries"]] == [entry_id]

        confirmed = await client.post(
            f"/console/space/entries/{entry_id}/confirm", headers=HEADERS, json={"project": scope_name}
        )
        assert confirmed.status_code == 200 and confirmed.json()["entry"]["status"] == "active"

        edited = await client.patch(
            f"/console/space/entries/{entry_id}",
            headers=HEADERS,
            json={"project": scope_name, "content": f"Updated content for {scope_name}."},
        )
        assert edited.status_code == 200 and edited.json()["entry"]["content"].startswith("Updated content")

        reviews = (await client.get("/console/space/reviews", headers=HEADERS, params={"project": scope_name})).json()
        assert len(reviews["reviews"]) == 1

        # Stray topics do not allow writing AGENTS.md rules.
        rules_refused = await client.put(
            "/console/space/rules", headers=HEADERS, json={"project": scope_name, "text": "forbidden"}
        )
        assert rules_refused.status_code == 400 and rules_refused.json()["detail"]["code"] == "space_refused"

        # Creating a new user-authored note in an existing stray topic succeeds.
        created = await client.post(
            "/console/space/entries",
            headers=HEADERS,
            json={"project": scope_name, "title": "Added from console", "content": f"Manual note for {scope_name}."},
        )
        assert created.status_code == 200 and created.json()["entry"]["id"] == "added-from-console"

        deleted = await client.delete(
            f"/console/space/entries/{entry_id}", headers=HEADERS, params={"project": scope_name}
        )
        assert deleted.status_code == 200 and deleted.json() == {"success": True}

    # Legacy _daily alias is also refused for AGENTS.md rules writes.
    daily_rules_refused = await client.put(
        "/console/space/rules", headers=HEADERS, json={"project": "_daily", "text": "forbidden"}
    )
    assert daily_rules_refused.status_code == 400 and daily_rules_refused.json()["detail"]["code"] == "space_refused"

    # A stray topic with 0 remaining entries and 0 reviews but a removed-title history in notes.json
    # must still list cleanly without raising (regression for _notes vs _read_notes).
    await host.space.delete_entry("added-from-console", stray_scope("python"))
    await host.space.delete_review(c_py.id)
    after_empty = (await client.get("/console/space/stray-topics", headers=HEADERS)).json()
    assert after_empty["success"] is True
    py_row = next((item for item in after_empty["topics"] if item["scope"] == "stray:python"), None)
    assert py_row is not None and py_row["entries"] == 0 and py_row["reviews"] == 0

    # Nonexistent stray topic is still rejected with 404 no_project; unsafe slug fails 400 bad_name.
    missing_stray = await client.post(
        "/console/space/entries",
        headers=HEADERS,
        json={"project": "stray:does-not-exist", "title": "Nope", "content": "Should not create dir."},
    )
    assert missing_stray.status_code == 404 and missing_stray.json()["detail"]["code"] == "no_project"
    bad_stray = await client.post(
        "/console/space/entries",
        headers=HEADERS,
        json={"project": "stray:../escape", "title": "Nope", "content": "Unsafe."},
    )
    assert bad_stray.status_code == 400 and bad_stray.json()["detail"]["code"] == "bad_name"


async def test_default_stray_scope_allows_creating_entries_before_strays_general_exists(console):
    """Upgraded installs with only legacy projects/_daily can still create entries in _daily / stray:_general."""
    from nekopower.host.paths import DEFAULT_PROJECT, DEFAULT_STRAY_TOPIC

    client, host, _ = console
    space_paths = host.space._paths()
    legacy_daily_dir = space_paths.projects_dir() / DEFAULT_PROJECT
    legacy_daily_dir.mkdir(parents=True, exist_ok=True)
    stray_general_dir = space_paths.stray_dir(DEFAULT_STRAY_TOPIC)
    assert not stray_general_dir.exists()

    # Creating an entry via legacy `_daily` alias initializes `strays/_general` on demand.
    via_daily = await client.post(
        "/console/space/entries",
        headers=HEADERS,
        json={"project": DEFAULT_PROJECT, "title": "Legacy default note", "content": "Created after upgrade."},
    )
    assert via_daily.status_code == 200 and via_daily.json()["entry"]["id"] == "legacy-default-note"
    assert (stray_general_dir / "memory" / "legacy-default-note.md").is_file()

    # Creating another entry via canonical `stray:_general` also succeeds and lists under stray-topics.
    via_canonical = await client.post(
        "/console/space/entries",
        headers=HEADERS,
        json={"project": "stray:_general", "title": "Canonical general note", "content": "Also stored in _general."},
    )
    assert via_canonical.status_code == 200 and via_canonical.json()["entry"]["id"] == "canonical-general-note"
    topics_resp = (await client.get("/console/space/stray-topics", headers=HEADERS)).json()
    assert [item["scope"] for item in topics_resp["topics"]] == ["stray:_general"]
    assert topics_resp["topics"][0]["entries"] == 2

    # Nonexistent named stray topics still fail with 404 no_project; unsafe status scope fails 400 bad_name.
    missing_named = await client.post(
        "/console/space/entries",
        headers=HEADERS,
        json={"project": "stray:missing-topic", "title": "Nope", "content": "Rejected."},
    )
    assert missing_named.status_code == 404 and missing_named.json()["detail"]["code"] == "no_project"
    bad_status = await client.get("/console/space/status", headers=HEADERS, params={"project": "stray:../escape"})
    assert bad_status.status_code == 400 and bad_status.json()["detail"]["code"] == "bad_name"

