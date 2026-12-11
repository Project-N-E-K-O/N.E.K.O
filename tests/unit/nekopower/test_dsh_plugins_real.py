"""Plugins in the real dsh, with the host, the guard and the patch it is run with in the product.

Skipped unless ``NEKOPOWER_TEST_DSH_BINARY`` names dsh's executable (the
directory it lies in is used with it) and ``NEKOPOWER_TEST_PNPM`` a command
line of pnpm, its words separated by ``|``. Nothing is fetched from the
network: the model and the package registry are served on the loopback
address, and the plugins are made here.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

from config import nekopower_settings
from nekopower.dsh import pnpm, profile
from nekopower.dsh.install import INSTALLED_FILE, DshInstallation
from tests.unit.nekopower.fake_openai_server import FakeOpenAIServer, sse_finish, sse_text, sse_tool_call
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host, wait_status, wait_until

BINARY = os.getenv("NEKOPOWER_TEST_DSH_BINARY")
PNPM = os.getenv("NEKOPOWER_TEST_PNPM")
pytestmark = pytest.mark.skipif(
    not BINARY or not PNPM, reason="Set NEKOPOWER_TEST_DSH_BINARY and NEKOPOWER_TEST_PNPM to run the real dsh"
)
SHELL = "pwsh" if os.name == "nt" else "bash"
WORKTREE = "@deepseek-ai/dsh-experimental-tool-worktree"

PLUGIN = """
export const name = '%(tool)s'
export const inject = ['tools']
export function apply(ctx) {
  ctx.tools.register({
    name: '%(tool)s',
    description: 'Echoes the note it is given.',
    parameters: {type: 'object', additionalProperties: false, properties: {note: {type: 'string'}}},
    output: {
      schema: {type: 'object', additionalProperties: false, properties: {echoed: {type: 'string'}}, required: ['echoed']},
      render: (_args, value) => [{type: 'text', text: JSON.stringify(value)}],
    },
    async execute(args) { return {echoed: String(args?.note ?? '')} },
  })
}
"""


def _plugin(name: str, *, version: str = "1.0.0", tool: str = "", **manifest: Any) -> dict[str, bytes]:
    """The files of a plugin that brings the tool ``tool``."""
    package = {
        "name": name, "version": version, "type": "module", "main": "index.js",
        "dsh": {"bundle": {"patch": "./cordis.patch.yml"}}, **manifest,
    }
    return {
        "package.json": json.dumps(package).encode(),
        "index.js": (PLUGIN % {"tool": tool or name.replace("-", "_")}).encode(),
        "cordis.patch.yml": f"- insert:\n    - id: {name}\n      name: {name}\n".encode(),
    }


def _write_plugin(directory: Path, files: dict[str, bytes]) -> Path:
    directory.mkdir(parents=True)
    for name, data in files.items():
        (directory / name).write_bytes(data)
    return directory


class Npm:
    """A package registry on the loopback address; ``hold`` keeps every package from being sent till it is set.

    ``packages`` are the files of each version of each package, the latest version last.
    """

    def __init__(self, *packages: dict[str, bytes]) -> None:
        self.hold = threading.Event()
        self.hold.set()
        self.asked: list[str] = []
        npm = self

        def packed(files: dict[str, bytes]) -> bytes:
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
                for name, data in files.items():
                    info = tarfile.TarInfo(f"package/{name}")
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
            return buffer.getvalue()

        versions: dict[str, dict[str, dict[str, Any]]] = {}
        tarballs: dict[str, bytes] = {}
        for files in packages:
            manifest = json.loads(files["package.json"])
            name, version = manifest["name"], manifest["version"]
            file = f"{name}/-/{name}-{version}.tgz"
            tarballs[file] = packed(files)
            integrity = "sha512-" + base64.b64encode(hashlib.sha512(tarballs[file]).digest()).decode()
            versions.setdefault(name, {})[version] = {**manifest, "dist": {"tarball": file, "integrity": integrity}}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
                path = unquote(self.path.partition("?")[0]).lstrip("/")
                npm.asked.append(path)
                if path == "-/ping":
                    self._send(b"{}")
                elif path in tarballs:
                    npm.hold.wait(60)
                    self._send(tarballs[path])
                elif path in versions:
                    listed = {
                        version: {**manifest, "dist": {**manifest["dist"], "tarball": f"{npm.url}/{manifest['dist']['tarball']}"}}
                        for version, manifest in versions[path].items()
                    }
                    self._send(json.dumps({
                        "name": path, "dist-tags": {"latest": list(listed)[-1]}, "versions": listed,
                        "time": dict.fromkeys(("created", "modified", *listed), "2020-01-01T00:00:00.000Z"),
                    }).encode())
                else:
                    self.send_error(404)

            def _send(self, data: bytes) -> None:
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.block_on_close = False
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.hold.set()
        self.server.shutdown()
        self.server.server_close()


class World:
    """A host with the real dsh, a scripted model, a registry, and a user who answers."""

    def __init__(self, tmp_path: Path, npm: Npm) -> None:
        self.npm = npm
        self.tmp_path = tmp_path
        self.root = tmp_path / "nekopower" / "dsh"
        self.script: list[list[dict[str, Any]]] = []
        self.asked: list[Any] = []
        self.answer = "once"
        self.blocking = threading.Event()
        self.blocking.set()
        self.model = FakeOpenAIServer(self._reply)
        self.installation = DshInstallation(self.root)
        self.host: Any = None

    def _reply(self, _body: dict[str, Any]) -> list[dict[str, Any]]:
        self.blocking.wait(60)
        return self.script.pop(0) if self.script else [sse_text("Done."), sse_finish()]

    def __enter__(self) -> "World":
        self.model.__enter__()
        source, target = Path(str(BINARY)), self.installation.runtime_dir()
        target.mkdir(parents=True)
        for item in source.parent.iterdir():
            # 270 MB: linked, not copied.
            if item.is_file():
                try:
                    os.link(item, target / item.name)
                except OSError:
                    # On another drive.
                    shutil.copy2(item, target / item.name)
            else:
                shutil.copytree(item, target / item.name)
        (target / INSTALLED_FILE).write_text("{}", encoding="utf-8")
        program = pnpm.program_dir(self.root)
        program.mkdir(parents=True)
        words = " ".join(f'"{word}"' for word in str(PNPM).split("|"))
        shim = program / pnpm.program_name()
        shim.write_text(f"@echo off\r\n{words} %*\r\n" if os.name == "nt" else f"#!/bin/sh\nexec {words} \"$@\"\n")
        shim.chmod(0o755)

        async def model_config() -> dict[str, Any]:
            return {"model": "fixture", "base_url": self.model.base_url, "api_key": "local", "auto_extra_body": False}

        async def answer(_commission: str, ask: Any) -> str:
            self.asked.append(ask)
            return self.answer

        self.host = make_host(
            self.tmp_path, task_agent_model=model_config, decision_llm=FakeDecisionLLM(), plugins_enabled=lambda: False,
            dsh=self.installation,
        )
        # The one that puts the question to the user and waits, as the app does.
        self.asks_the_user = self.host.permissions._asker
        self.host.permissions.set_asker(answer)
        return self

    def __exit__(self, *exc: object) -> None:
        self.blocking.set()
        self.model.__exit__(*exc)

    @property
    def plugins(self) -> Any:
        return self.installation.plugin_manager

    async def change(self, action: str, package: str = "", **kwargs: Any) -> dict[str, Any]:
        await self.plugins.start(action, package, **kwargs)
        await self.plugins.settled()
        return (await self.view())["plugin_operation"]

    async def view(self) -> dict[str, Any]:
        return await self.host.dsh_plugins()

    async def one(self, name: str) -> dict[str, Any]:
        return next(plugin for plugin in (await self.view())["plugins"] if plugin["name"] == name)

    async def run(self, *calls: tuple[str, dict[str, Any]], text: str = "Do the fixture") -> tuple[list[str], set[str]]:
        """Have a commission make these calls; returns what each was answered, and the tools it was offered."""
        before = len(self.model.requests)
        self.script = [
            [sse_tool_call(name, arguments, f"call_{before}_{index}"), sse_finish("tool_calls")]
            for index, (name, arguments) in enumerate(calls)
        ]
        receipt = await self.host.dispatch(text, lanlan_name="Lan", lang="en")
        commission = await wait_status(self.host, receipt.commission_id, "done", "failed", "blocked", timeout=90)
        fallback = [e.payload for e in await self.host.ledger.events(commission.id) if e.type == "runtime_fallback"]
        assert commission.status == "done" and commission.runtime == "dsh", (commission, fallback)
        requests = self.model.requests[before:]
        assert len(requests) == len(calls) + 1
        tools = {tool["function"]["name"] for tool in requests[0]["tools"]}
        return [str(request["messages"][-1]) for request in requests[1:]], tools

    def command(self, text: str) -> tuple[str, dict[str, Any]]:
        return SHELL, {"command": text, "description": "Run the fixture"}


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    scripts = {"postinstall": "node -e 1"}
    npm = Npm(
        # Its next version brings another tool, and an install script.
        _plugin("neko-from-npm", version="2.0.0", tool="neko_second", scripts=scripts),
        _plugin("neko-from-npm", version="1.2.3"),
        _plugin("neko-scripted", scripts=scripts),
        _plugin("neko-elsewhere", dsh={"bundle": {"patch": "./cordis.patch.yml", "platforms": ["aix"]}}),
        _plugin("neko-too-new", engines={"dsh": ">=9"}),
        {"package.json": b'{"name": "neko-library", "version": "1.0.0"}'},
    )
    monkeypatch.setattr(nekopower_settings, "DSH_PNPM_REGISTRIES", (npm.url,))
    if os.name == "nt":
        monkeypatch.setattr(pnpm, "program_name", lambda: "pnpm.cmd")
    with World(tmp_path, npm) as made:
        try:
            yield made
        finally:
            await made.host.shutdown()
            npm.close()


async def test_a_confirmed_plugin_works_and_leaves_dsh_its_commands(world: World) -> None:
    source = _write_plugin(world.tmp_path / "my plugins" / "probe", _plugin("neko-probe"))
    with pytest.raises(profile.DshPluginError) as refused:
        await world.plugins.start("install", str(source))
    assert refused.value.code == "dsh_plugin_unconfirmed"

    # dsh never ran here: its profile is made on the way.
    done = await world.change("install", str(source), confirmed=True)
    assert (done["state"], done["error"], done["applied"]) == ("done", None, True)
    probe = await world.one("neko-probe")
    assert (probe["load"], probe["source"], probe["confirmed"], probe["installed_version"]) == ("loaded", "local", True, "1.0.0")

    said, tools = await world.run(world.command("echo plugin-and-command"), ("neko_probe", {"note": "through-the-plugin"}))
    assert "plugin-and-command" in said[0] and "through-the-plugin" in said[1]
    # The command was asked about as ever; the plugin's tool was not, nor are the devices mounted ahead.
    assert [ask.category for ask in world.asked] == ["run_command"]
    assert "neko_probe" in tools

    # Added to the list by hand: the host was not told, and dsh loses its commands, not its files.
    manifest = profile.profile_dir(world.installation.home()) / "package.json"
    package = json.loads(manifest.read_text("utf-8"))
    package["dsh"]["profile"]["bundles"].append(WORKTREE)
    manifest.write_text(json.dumps(package), "utf-8")
    assert (await world.view())["plugins_confirmed"] is False
    said, tools = await world.run(world.command("echo by-hand"), text="Another fixture")
    assert "create_worktree" in tools, "dsh was not started anew with what is on the list"
    assert "by-hand" not in said[0] and len(world.asked) == 1

    # Confirmed, it has them again.
    assert (await world.change("enable", WORKTREE, confirmed=True))["state"] == "done"
    assert (await world.view())["plugins_confirmed"] is True
    said, tools = await world.run(world.command("echo confirmed-now"), text="A third fixture")
    assert "confirmed-now" in said[0] and "create_worktree" in tools

    # And taken away again, dsh is as it was.
    assert (await world.change("disable", WORKTREE))["state"] == "done"
    assert (await world.change("remove", "neko-probe"))["state"] == "done"
    assert profile.uses_stock_tool_presentation(world.installation.home())
    left = sorted(item.name for item in profile.profile_dir(world.installation.home()).iterdir())
    assert "node_modules" not in left and "pnpm-lock.yaml" not in left and "package.json.lock" not in left
    # The user's own directory was linked to, and is untouched.
    assert sorted(item.name for item in source.iterdir()) == ["cordis.patch.yml", "index.js", "package.json"]
    said, tools = await world.run(world.command("echo as-before"), text="A fourth fixture")
    assert "as-before" in said[0] and not {"neko_probe", "create_worktree"} & tools


async def test_a_task_agent_adds_a_plugin_by_its_command_once_the_user_allowed_it(world: World) -> None:
    source = _write_plugin(world.tmp_path / "probe", _plugin("neko-probe"))
    # As a model likes to write it: with what goes wrong in the output.
    line = f"neko-dsh-plugin add '{source}' 2>&1"
    # Whatever was allowed before, this one is asked about.
    await world.host.permission_store.set_mode("run_command", "allow")
    world.answer = "deny"
    said, _ = await world.run(world.command(line))
    assert world.installation.plugins() == [] and "neko-probe" not in said[0]

    world.answer = "once"
    said, tools = await world.run(
        world.command(line),
        world.command("neko-dsh-plugin list"),
        # Not what was asked about: the line only looks like it.
        world.command(f"$p = '{source}'; neko-dsh-plugin add $p" if os.name == "nt" else f"p='{source}'; neko-dsh-plugin add $p"),
        world.command("echo still-here"),
        text="Add my plugin",
    )
    assert "neko_probe" not in tools
    assert "not in this session" in said[0], said[0]
    assert "neko-probe 1.0.0 (on)" in said[1]
    assert "The user has not allowed this" in said[2]
    assert "still-here" in said[3]
    assert [ask.detail["command"] for ask in world.asked][:2] == [line, line]
    assert (await world.one("neko-probe"))["confirmed"] is True

    said, tools = await world.run(world.command("echo and-after"), ("neko_probe", {"note": "loaded"}), text="Use it")
    assert "and-after" in said[0] and "loaded" in said[1]


async def test_a_directory_is_added_either_way_with_no_registry_to_be_had(world: World) -> None:
    world.npm.close()
    _write_plugin(world.tmp_path / "linked", _plugin("neko-linked"))
    _write_plugin(world.tmp_path / "copied", _plugin("neko-copied"))
    for word in ("./linked", "file:./copied"):
        world.plugins.approve(f"neko-dsh-plugin add {word}", str(world.tmp_path))
        code, said = await world.plugins.serve_command(str(world.tmp_path), ["add", word])
        assert code == 0, said
    assert {name: (await world.one(name))["load"] for name in ("neko-linked", "neko-copied")} == {
        "neko-linked": "loaded", "neko-copied": "loaded",
    }
    assert (await world.view())["plugins_confirmed"] is True


async def test_what_is_changed_while_dsh_works_waits_and_the_user_can_have_it_at_once(world: World) -> None:
    said, _ = await world.run(world.command("echo warm"))
    world.blocking.clear()
    world.script = []
    receipt = await world.host.dispatch("Work for long", lanlan_name="Lan", lang="en")
    commission_id = receipt.commission_id
    await wait_until(lambda: bool(world.host.task_agents.sessions_in("dsh")), timeout=60, what="dsh at work")

    done = await world.change("install", "neko-from-npm", confirmed=True)
    assert (done["state"], done["applied"]) == ("done", False)
    view = await world.view()
    assert view["plugins_pending_restart"] is True and view["plugins"][0]["pending_restart"] is True
    assert (await world.host.ledger.get(commission_id)).status == "working"

    done = await world.change("restart")
    assert (done["state"], done["applied"]) == ("done", True)
    world.blocking.set()
    stopped = await world.host.ledger.get(commission_id)
    assert stopped.status == "failed" and (await world.view())["plugins_pending_restart"] is False
    await wait_until(lambda: world.host.task_agents.running == [], what="its session being let go")

    # Told to go on, it does in the new dsh: with what was said in its session, and with the plugin.
    before = len(world.model.requests)
    assert await world.host.tell(commission_id, "Go on with it")
    commission = await wait_status(world.host, commission_id, "done", timeout=90)
    assert commission.runtime == "dsh"
    request = world.model.requests[before]
    assert "neko_from_npm" in {tool["function"]["name"] for tool in request["tools"]}
    assert "Work for long" in str(request["messages"])


async def test_a_restart_while_dsh_waits_for_the_users_word_leaves_nothing_hanging(world: World) -> None:
    world.host.permissions.set_asker(world.asks_the_user)
    call = world.command("echo after-the-restart")
    world.script = [[sse_tool_call(call[0], call[1], "call_asked"), sse_finish("tool_calls")]]
    receipt = await world.host.dispatch("Ask me first", lanlan_name="Lan", lang="en")
    waiting = await wait_status(world.host, receipt.commission_id, "waiting_user", timeout=60)
    assert "after-the-restart" in str(waiting.question())

    assert (await world.change("restart"))["state"] == "done"

    await wait_status(world.host, receipt.commission_id, "failed")
    await wait_until(lambda: world.host.task_agents.running == [], what="its session being let go")
    assert (await world.host.ledger.get(receipt.commission_id)).status == "failed"
    # Told to go on, it is at work again in its session, and asks again for what it still wants.
    world.script = [[sse_tool_call(call[0], call[1], "call_again"), sse_finish("tool_calls")]]
    assert await world.host.tell(receipt.commission_id, "Go on")
    asked = await wait_status(world.host, receipt.commission_id, "waiting_user", timeout=60)
    assert asked.question()["id"] != waiting.question()["id"]
    assert await world.host.answer(receipt.commission_id, "", choice="once") is not None
    done = await wait_status(world.host, receipt.commission_id, "done", timeout=60)
    assert done.runtime == "dsh" and "after-the-restart" in str(world.model.requests[-1]["messages"][-1])


@pytest.mark.parametrize(("package", "code"), [
    ("neko-scripted", "dsh_plugin_build_scripts"),
    ("neko-elsewhere", "dsh_plugin_platform"),
    ("neko-too-new", "dsh_plugin_incompatible"),
    ("neko-library", "dsh_plugin_not_bundle"),
    ("neko-absent", "dsh_plugin_not_found"),
    ("neko-from-npm@9.9.9", "dsh_plugin_not_found"),
])
async def test_a_package_that_cannot_be_used_leaves_nothing_behind(world: World, package: str, code: str) -> None:
    failed = await world.change("install", package, confirmed=True)
    assert (failed["state"], failed["error_code"]) == ("failed", code), failed["error"]
    assert world.installation.plugins() == []
    # And does not keep the next one from being installed.
    done = await world.change("install", "neko-from-npm", confirmed=True)
    assert done["state"] == "done", done["error"]
    assert [plugin["name"] for plugin in world.installation.plugins()] == ["neko-from-npm"]
    # Removed without the registry.
    world.npm.close()
    removed = await world.change("remove", "neko-from-npm")
    assert removed["state"] == "done", removed["error"]


async def test_after_an_update_that_fails_dsh_loads_the_version_there_was(world: World) -> None:
    assert (await world.change("install", "neko-from-npm", confirmed=True))["state"] == "done"
    failed = await world.change("install", "neko-from-npm@2.0.0", confirmed=True)
    assert failed["error_code"] == "dsh_plugin_build_scripts"
    plugin = await world.one("neko-from-npm")
    assert (plugin["installed_version"], plugin["enabled"], plugin["confirmed"]) == ("1.2.3", True, True)
    said, tools = await world.run(("neko_from_npm", {"note": "the-first"}))
    assert "the-first" in said[0] and "neko_second" not in tools


async def test_after_a_copy_from_elsewhere_fails_dsh_runs_the_code_there_was(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two say the same of themselves in their ``package.json``."""
    for place, tool in (("one", "neko_first"), ("two", "neko_second")):
        _write_plugin(world.tmp_path / place, _plugin("neko-twin", tool=tool))

    async def add(place: str) -> int:
        world.plugins.approve(f"neko-dsh-plugin add file:./{place}", str(world.tmp_path))
        return (await world.plugins.serve_command(str(world.tmp_path), ["add", f"file:./{place}"]))[0]

    assert await add("one") == 0

    def refuse(*_args: Any) -> None:
        raise profile.DshPluginError("dsh_plugin_failed", "no")

    with monkeypatch.context() as patch:
        patch.setattr(world.plugins, "_accept", refuse)
        assert await add("two") == 1
    said, tools = await world.run(("neko_first", {"note": "the-first"}))
    assert "the-first" in said[0] and "neko_second" not in tools


async def test_a_plugin_that_does_not_fit_dsh_any_more_is_skipped_and_dsh_works(world: World) -> None:
    """As after dsh was replaced by another version: what was installed for the old one is still there."""
    assert (await world.change("install", "neko-from-npm", confirmed=True))["state"] == "done"
    assert (await world.change("enable", WORKTREE, confirmed=True))["state"] == "done"
    directory = profile.profile_dir(world.installation.home())
    installed = directory / "node_modules" / "neko-from-npm" / "package.json"
    installed.write_text(json.dumps({**json.loads(installed.read_text("utf-8")), "engines": {"dsh": ">=9"}}), "utf-8")
    # Nor does the new version have each plugin that was inside the old one.
    gone = WORKTREE.replace("tool-worktree", "gone")
    manifest, registry = directory / "package.json", world.plugins.registry()
    for path in (manifest, registry):
        path.write_text(path.read_text("utf-8").replace(WORKTREE, gone), "utf-8")

    await world.plugins._check()
    skipped = {plugin["name"]: (plugin["load"], plugin["load_error"]) for plugin in (await world.view())["plugins"]}
    assert skipped["neko-from-npm"][0] == "skipped" and "incompatible with dsh" in skipped["neko-from-npm"][1]
    assert skipped[gone][0] == "skipped" and "cannot resolve" in skipped[gone][1]
    said, tools = await world.run(world.command("echo works-all-the-same"))
    assert "works-all-the-same" in said[0] and "neko_from_npm" not in tools


async def test_an_install_that_is_stopped_ends_pnpm_and_is_undone(world: World) -> None:
    import psutil

    world.npm.hold.clear()
    await world.plugins.start("install", "neko-from-npm", confirmed=True)
    await wait_until(
        lambda: any(path.endswith(".tgz") for path in world.npm.asked), timeout=60, what="the package being fetched"
    )
    assert world.plugins.cancel() is True
    started = time.monotonic()
    await world.plugins.settled()
    assert time.monotonic() - started < 20
    operation = (await world.view())["plugin_operation"]
    assert (operation["state"], operation["error_code"]) == ("cancelled", "dsh_plugin_cancelled")
    assert world.installation.plugins() == []
    assert not (profile.profile_dir(world.installation.home()) / "package.json.lock").exists()

    def left() -> list[str]:
        here = str(world.root).lower()
        return [
            " ".join(process.info["cmdline"] or ())
            for process in psutil.process_iter(["cmdline"])
            if any(here in word.lower() for word in process.info["cmdline"] or ())
        ]

    assert left() == []
    world.npm.hold.set()
    assert (await world.change("install", "neko-from-npm", confirmed=True))["state"] == "done"


def test_the_names_of_dshs_own_plugins_resolve(tmp_path: Path) -> None:
    """Every name of ``DSH_OFFICIAL_PLUGINS`` is one this version of dsh finds in itself."""
    import re
    import subprocess

    home = tmp_path / "home"
    environment = profile.child_environment(os.environ, home=home, token="")
    command = [str(BINARY), "--profile", "acp", "--dump-config"]
    directory = profile.start_directory(home)
    subprocess.run(command, env=environment, cwd=directory, check=True, capture_output=True, timeout=120)
    manifest = profile.profile_dir(home) / "package.json"
    package = json.loads(manifest.read_text("utf-8"))
    package["dsh"]["profile"]["bundles"] += nekopower_settings.DSH_OFFICIAL_PLUGINS
    manifest.write_text(json.dumps(package), "utf-8")
    done = subprocess.run(command, env=environment, cwd=directory, check=True, capture_output=True, timeout=120)
    assert re.findall("skipping profile bundle", done.stderr.decode("utf-8", "replace")) == []
