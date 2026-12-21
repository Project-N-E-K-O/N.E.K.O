"""main_server's tool registry changes are accepted only from the plugin server.

``/api/tools/register``, ``/unregister``, ``/clear`` and ``/release-host``
require the plugin server's credential (``utils.tool_registration_credential``)
in the ``X-Neko-Tool-Registration-Token`` header.
"""
from __future__ import annotations

import os

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.tool_calling import ToolRegistry
from main_routers import tool_router
from utils import tool_registration_credential as credential

PLUGIN_SOURCE = "plugin:credential_demo"

GUARDED_CALLS = [
    ("/api/tools/register", {
        "name": "credential_demo_tool",
        "callback_url": "http://127.0.0.1:48916/plugin/credential_demo/tool",
        "source": PLUGIN_SOURCE,
    }),
    ("/api/tools/unregister", {"name": "credential_demo_tool", "expected_source": PLUGIN_SOURCE}),
    ("/api/tools/clear", {"source": PLUGIN_SOURCE}),
    ("/api/tools/release-host", {"host_instance_id": "credential-demo-host"}),
]
GUARDED_IDS = [path.rsplit("/", 1)[-1] for path, _ in GUARDED_CALLS]


class _Session(ToolCallingMixin):
    def __init__(self):
        self.tool_registry = ToolRegistry()

    async def _sync_tools_to_active_session(self, *, raise_on_failure=False):
        return None

    def _fire_task(self, coro):
        coro.close()


@pytest.fixture
def session() -> _Session:
    return _Session()


@pytest.fixture
def main_app(monkeypatch: pytest.MonkeyPatch, session: _Session) -> FastAPI:
    monkeypatch.setattr(tool_router, "get_session_manager", lambda: {"Demo": session})
    monkeypatch.setattr(credential, "_token", "plugin-server-credential")
    app = FastAPI()
    app.include_router(tool_router.router)
    saved_ledger = dict(tool_router._remote_tool_ledger)
    yield app
    tool_router._remote_tool_ledger.clear()
    tool_router._remote_tool_ledger.update(saved_ledger)


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50123)),
        base_url="http://127.0.0.1:48911",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("path,body", GUARDED_CALLS, ids=GUARDED_IDS)
@pytest.mark.parametrize(
    "headers",
    [{}, {credential.HEADER: "wrong-credential"}, {credential.HEADER: ""}],
    ids=["without-credential", "wrong-credential", "empty-credential"],
)
async def test_tool_registry_change_without_the_plugin_server_credential_is_rejected(
    main_app, path, body, headers,
):
    async with _client(main_app) as client:
        response = await client.post(path, json=body, headers=headers)
    assert response.status_code == 403
    assert response.headers.get("X-Error-Code") == "tool_registration_forbidden"


@pytest.mark.asyncio
@pytest.mark.parametrize("path,body", GUARDED_CALLS, ids=GUARDED_IDS)
async def test_tool_registry_change_with_the_plugin_server_credential_is_accepted(main_app, path, body):
    async with _client(main_app) as client:
        response = await client.post(path, json=body, headers={credential.HEADER: "plugin-server-credential"})
        await client.post("/api/tools/clear", json={"source": PLUGIN_SOURCE},
                          headers={credential.HEADER: "plugin-server-credential"})
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_tool_registry_rejects_every_caller_while_no_credential_is_held(main_app, monkeypatch):
    monkeypatch.setattr(credential, "_token", "")
    async with _client(main_app) as client:
        response = await client.post("/api/tools/clear", json={"source": PLUGIN_SOURCE},
                                     headers={credential.HEADER: ""})
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_listing_tools_needs_no_credential(main_app):
    async with _client(main_app) as client:
        response = await client.get("/api/tools")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_plugin_server_registry_client_sends_the_credential(main_app, session, monkeypatch):
    """The plugin server's register / unregister / clear calls pass the real router."""
    from plugin.server.messaging import llm_tool_registry

    shared = _client(main_app)
    monkeypatch.setattr(llm_tool_registry, "_get_http_client", lambda: shared)
    monkeypatch.setattr(llm_tool_registry, "_main_server_base_url", lambda: "http://127.0.0.1:48911")
    try:
        registered = await llm_tool_registry.register_remote_tool(
            plugin_id="credential_demo", name="credential_demo_tool", description="",
            parameters={"type": "object", "properties": {}}, timeout_seconds=5.0,
        )
        assert registered.get("ok") is True, registered
        assert session.tool_registry.get("credential_demo_tool") is not None
        removed = await llm_tool_registry.unregister_remote_tool(
            plugin_id="credential_demo", name="credential_demo_tool",
        )
        assert removed.get("ok") is True, removed
        assert session.tool_registry.get("credential_demo_tool") is None
        await llm_tool_registry.register_remote_tool(
            plugin_id="credential_demo", name="credential_demo_tool", description="",
            parameters={"type": "object", "properties": {}}, timeout_seconds=5.0,
        )
        cleared = await llm_tool_registry.clear_plugin_tools("credential_demo")
        assert "status_code" not in cleared, cleared
        assert session.tool_registry.get("credential_demo_tool") is None
    finally:
        await shared.aclose()
        async with llm_tool_registry._lock:
            llm_tool_registry._plugin_tools.pop("credential_demo", None)


@pytest.mark.asyncio
async def test_plugin_server_host_release_sends_the_credential(monkeypatch):
    from plugin.server.messaging import llm_tool_registry

    seen: list[dict] = []

    class Recorder(httpx.AsyncClient):
        async def post(self, url, **kwargs):
            seen.append(dict(kwargs.get("headers") or {}))
            return httpx.Response(200, json={"ok": True, "removed": 0},
                                  request=httpx.Request("POST", url))

    host = llm_tool_registry._ToolHostInstance("credential-demo-host", os.getpid(), 1.0, True)
    monkeypatch.setattr(llm_tool_registry, "_tool_host_instance", host)
    monkeypatch.setattr(credential, "_token", "plugin-server-credential")
    monkeypatch.setattr(httpx, "AsyncClient", Recorder)
    await llm_tool_registry.release_tool_host_instance(host.instance_id)
    assert seen == [{credential.HEADER: "plugin-server-credential"}]


def test_handoff_moves_the_credential_once(monkeypatch):
    monkeypatch.setattr(credential, "_token", "launcher-credential")
    handoff = credential.child_handoff()
    assert handoff == ["launcher-credential"]

    monkeypatch.setattr(credential, "_token", "")
    credential.install_from_handoff(handoff)
    assert credential.current() == "launcher-credential"
    assert handoff == []
    credential.install_from_handoff(handoff)
    assert credential.current() == "launcher-credential"


def test_file_value_is_taken_and_the_file_and_variable_removed(monkeypatch, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("file-credential\n", encoding="utf-8")
    monkeypatch.setenv(credential.ENV_TOKEN_FILE, str(token_file))
    assert credential._load_initial_token() == "file-credential"
    assert credential.ENV_TOKEN_FILE not in os.environ
    assert not token_file.exists()


def test_a_file_that_cannot_be_removed_stops_the_load(monkeypatch, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("file-credential\n", encoding="utf-8")
    monkeypatch.setenv(credential.ENV_TOKEN_FILE, str(token_file))

    def refuse(path):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(credential.os, "unlink", refuse)
    with pytest.raises(PermissionError):
        credential._load_initial_token()


def test_a_configured_file_that_cannot_be_read_stops_the_load(monkeypatch, tmp_path):
    monkeypatch.setenv(credential.ENV_TOKEN_FILE, str(tmp_path / "missing"))
    with pytest.raises(FileNotFoundError):
        credential._load_initial_token()


def test_a_configured_empty_file_stops_the_load_without_naming_a_value(monkeypatch, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("  \n", encoding="utf-8")
    monkeypatch.setenv(credential.ENV_TOKEN_FILE, str(token_file))
    with pytest.raises(RuntimeError, match="empty file"):
        credential._load_initial_token()
    assert not token_file.exists()


def test_a_file_already_removed_after_reading_still_loads(monkeypatch, tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("file-credential\n", encoding="utf-8")
    monkeypatch.setenv(credential.ENV_TOKEN_FILE, str(token_file))

    def gone(path):
        raise FileNotFoundError(2, "No such file or directory", path)

    monkeypatch.setattr(credential.os, "unlink", gone)
    assert credential._load_initial_token() == "file-credential"


def test_value_in_the_environment_is_not_accepted(monkeypatch):
    monkeypatch.delenv(credential.ENV_TOKEN_FILE, raising=False)
    monkeypatch.setenv("NEKO_TOOL_REGISTRATION_TOKEN", "env-credential")
    assert credential._load_initial_token() != "env-credential"


def test_without_any_input_a_random_value_is_generated(monkeypatch):
    monkeypatch.delenv(credential.ENV_TOKEN_FILE, raising=False)
    first = credential._load_initial_token()
    second = credential._load_initial_token()
    assert first and second and first != second


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_forked_child_does_not_keep_the_credential(monkeypatch):
    monkeypatch.setattr(credential, "_token", "parent-credential")
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the child
        os.close(read_end)
        os.write(write_end, credential.current().encode("utf-8") or b"<empty>")
        os._exit(0)
    os.close(write_end)
    try:
        received = os.read(read_end, 256)
    finally:
        os.close(read_end)
        os.waitpid(pid, 0)
    assert received == b"<empty>"
    assert credential.current() == "parent-credential"


@pytest.mark.parametrize(
    "module,expects_handoff",
    [("main_server", True), ("agent_server", True), ("memory_server", False)],
)
def test_launcher_hands_the_credential_only_to_main_and_agent(monkeypatch, module, expects_handoff):
    from launcher_core import runtime as launcher

    monkeypatch.setattr(credential, "_token", "launcher-credential")
    handed: list[list[str]] = []

    class _Process:
        def __init__(self, *, target, args, daemon, kwargs=None):
            self.pid = 4242
            self.kwargs = kwargs or {}

        def start(self):
            # What the child receives is fixed when start() runs.
            handoff = self.kwargs.get("tool_registration_handoff")
            handed.append(list(handoff) if handoff is not None else None)

    monkeypatch.setattr(launcher, "check_port", lambda port: False)
    monkeypatch.setattr(launcher, "Event", object)
    monkeypatch.setattr(launcher, "Process", _Process)
    server = {"name": module, "module": module, "port": 59998}
    assert launcher.start_server(server) is True

    if expects_handoff:
        assert handed == [["launcher-credential"]]
        # Nothing is left on the launcher's Process object afterwards.
        assert server["process"].kwargs["tool_registration_handoff"] == []
    else:
        assert handed == [None]


@pytest.mark.parametrize("package", ["app/agent_server/__init__.py", "app/main_server/__init__.py"])
def test_server_package_loads_the_credential_before_its_other_imports(package):
    """The credential file is consumed before the server can start any child."""
    import ast
    from pathlib import Path

    tree = ast.parse((Path(__file__).resolve().parents[2] / package).read_text(encoding="utf-8"))
    imports = [
        node for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        and not (isinstance(node, ast.ImportFrom) and node.module == "__future__")
    ]
    first_project_import = next(
        node for node in imports
        if isinstance(node, ast.ImportFrom) and (node.level or node.module.split(".")[0] in {
            "app", "config", "main_logic", "main_routers", "plugin", "utils",
        })
    )
    assert isinstance(first_project_import, ast.ImportFrom)
    assert first_project_import.module == "utils"
    assert [alias.name for alias in first_project_import.names] == ["tool_registration_credential"]


class _StopAfterInstall(BaseException):
    pass


@pytest.mark.parametrize("runner", ["run_main_server", "run_agent_server"])
def test_launcher_server_entry_installs_the_handed_credential(monkeypatch, runner):
    from launcher_core import runtime as launcher

    def _stop():
        raise _StopAfterInstall

    monkeypatch.setattr(credential, "_token", "")
    monkeypatch.setattr(launcher, "_apply_child_process_signal_policy", lambda: None)
    monkeypatch.setattr(launcher, "_reload_runtime_config_from_env", _stop)
    handoff = ["launcher-credential"]
    with pytest.raises(_StopAfterInstall):
        getattr(launcher, runner)(object(), tool_registration_handoff=handoff)
    assert credential.current() == "launcher-credential"
    assert handoff == []


def test_spawned_server_receives_the_credential_and_its_spawned_children_do_not(monkeypatch):
    """Spawn start method (Windows / macOS): the handoff argument carries the
    credential to the server process; a process that server spawns gets an
    unrelated value."""
    import multiprocessing

    from tests.unit import _credential_spawn_helpers as helpers

    monkeypatch.setattr(credential, "_token", "spawn-credential")
    context = multiprocessing.get_context("spawn")
    parent_conn, child_conn = context.Pipe()
    handoff = credential.child_handoff()
    process = context.Process(target=helpers.spawned_server_child, args=(handoff, child_conn))
    process.start()
    handoff.clear()
    try:
        child_conn.close()
        assert parent_conn.poll(90), "the server child never answered"
        installed, grandchild_value, child_handoff_after = parent_conn.recv()
    finally:
        parent_conn.close()
        helpers._reap(process)
    assert installed == "spawn-credential"
    assert child_handoff_after == []
    assert grandchild_value and grandchild_value != "spawn-credential"


@pytest.mark.asyncio
async def test_refusal_does_not_echo_any_credential(main_app, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    async with _client(main_app) as client:
        response = await client.post(
            "/api/tools/clear", json={"source": PLUGIN_SOURCE},
            headers={credential.HEADER: "submitted-wrong-value"},
        )
    assert response.status_code == 403
    for text in (response.text, str(response.headers), caplog.text):
        assert "submitted-wrong-value" not in text
        assert "plugin-server-credential" not in text
