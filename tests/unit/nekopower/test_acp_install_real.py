"""The agents the host installs, fetched for real from one host, checked, and started as far as their greeting.

Skipped unless ``NEKOPOWER_TEST_AGENT_INSTALL`` names a directory to install
them in (about 490 MB are fetched, and 1.3 GB are there afterwards).
``NEKOPOWER_TEST_AGENT_HOST`` says from which of the hosts of
``releases.py``: ``0`` for npm and nodejs.org, ``1`` for the mirror. To be run
after the table was changed. Nobody is signed in and no model is asked: each
is started with an empty home of its own.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from nekopower.acp import install as install_module
from nekopower.acp import releases
from nekopower.acp.catalog import KINDS
from nekopower.acp.install import AgentPrograms
from nekopower.acp.provider import AcpKindDriver

INTO = os.getenv("NEKOPOWER_TEST_AGENT_INSTALL")
HOST = int(os.getenv("NEKOPOWER_TEST_AGENT_HOST") or 0)
pytestmark = pytest.mark.skipif(not INTO, reason="Set NEKOPOWER_TEST_AGENT_INSTALL to fetch the real agents")


async def _idle(then=None, *, clear=None) -> bool:
    del clear
    if then is not None:
        await then()
    return True


def _alone(home: Path) -> dict[str, str]:
    """An environment with nothing of the user's in it but the system itself."""
    kept = ("SYSTEMDRIVE", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROGRAMDATA")
    path = os.pathsep.join((r"C:\Windows\System32", r"C:\Windows")) if os.name == "nt" else "/usr/bin:/bin"
    places = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")
    for name in (*places, "CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        (home / name).mkdir(parents=True, exist_ok=True)
    return {
        **{name: os.environ[name] for name in kept if name in os.environ}, "PATH": path,
        **{name: str(home / name) for name in (*places, "CODEX_HOME", "CLAUDE_CONFIG_DIR")},
    }


async def _greeting(launch: Any, workdir: Path, *then: dict[str, Any]) -> list[dict[str, Any]]:
    """Start a program and return its answers: to being greeted, and to each request after that. Nobody is signed in."""
    process = await asyncio.create_subprocess_exec(
        *launch.argv, cwd=workdir, env={**_alone(workdir / "home"), **launch.env},
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=1 << 22,
    )
    greets = {"method": "initialize", "params": {
        "protocolVersion": 1, "clientCapabilities": {}, "clientInfo": {"name": "install-check", "version": "0"},
    }}
    answers = []
    try:
        for number, request in enumerate((greets, *then), 1):
            process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": number, **request}).encode() + b"\n")
            async with asyncio.timeout(60):
                while (answer := json.loads(await process.stdout.readline())).get("id") != number or "method" in answer:
                    pass
            answers.append(answer)
    finally:
        process.stdin.close()
        try:
            async with asyncio.timeout(15):
                await process.wait()
        except TimeoutError:
            process.kill()
            await process.wait()
    return answers


@pytest.mark.parametrize("name", sorted(releases.RELEASES))
async def test_it_comes_as_it_was_written_down_and_greets(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install_module, "NPM_HOSTS", releases.NPM_HOSTS[HOST : HOST + 1])
    monkeypatch.setattr(install_module, "NODE_HOSTS", releases.NODE_HOSTS[HOST : HOST + 1])
    # Started in another directory than this runs in.
    programs = AgentPrograms(Path(INTO or "").resolve())
    driver = AcpKindDriver(KINDS[name], search=[], programs=programs)
    download = programs.state(KINDS[name])["download_bytes"]
    began = time.monotonic()
    await driver.install(_idle)
    took = time.monotonic() - began
    launch = driver.launch()
    (answer,) = await _greeting(launch, tmp_path)
    print(f"\n{name}: {download / 1e6:.0f} MB in {took:.0f} s from {install_module.NPM_HOSTS[0]}; {answer['result'].get('agentInfo')}")
    assert answer["result"]["protocolVersion"] == 1
    noted = Path(INTO or "") / f"{name}.launch.json"
    noted.write_text(json.dumps({"argv": launch.argv, "env": dict(launch.env)}), encoding="utf-8")


@pytest.mark.parametrize("name", sorted(kind.id for kind in KINDS.values() if kind.desktop is not None))
async def test_its_adapter_alone_drives_the_one_a_desktop_app_has_here(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install_module, "NPM_HOSTS", releases.NPM_HOSTS[HOST : HOST + 1])
    monkeypatch.setattr(install_module, "NODE_HOSTS", releases.NODE_HOSTS[HOST : HOST + 1])
    kind, programs = KINDS[name], AgentPrograms(Path(INTO or "").resolve() / "desktop")
    there = programs.state(kind)["desktop"]
    if there is None or not there["fits"]:
        pytest.skip(f"no desktop app here has one that can be used: {there}")
    driver = AcpKindDriver(kind, search=[], programs=programs)
    await driver.install(_idle, desktop=True)
    launch, release = driver.launch(), releases.RELEASES[name]
    greeting, opened = await _greeting(launch, tmp_path, {"method": "session/new", "params": {"cwd": str(tmp_path), "mcpServers": []}})
    print(f"\n{name}: {launch.env[release.variable]} is {launch.version}; {greeting['result'].get('agentInfo')}; {str(opened)[:300]}")
    assert greeting["result"]["protocolVersion"] == 1 and launch.version == there["version"]
    # Nobody is signed in to it here: one of them says so, and the other opens a session all the same.
    assert "result" in opened or opened["error"]["code"] == -32000
