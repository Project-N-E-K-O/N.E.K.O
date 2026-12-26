"""The real OpenCode and Claude Code with the model the user set up with the host: a made up one, on the loopback.

Skipped unless ``NEKOPOWER_TEST_AGENT_INSTALL`` names the directory the host's
own installation of them is in (``test_acp_install_real.py`` puts one there).
Nobody signs in, no model is asked and nothing is spent: what is seen is that
each is pointed at the host's forwarder, and at nothing else.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from nekopower.acp.account_book import AccountBook
from nekopower.acp.accounts import HOST, Forwarded, host_environment, ways_of
from nekopower.acp.catalog import KINDS
from nekopower.acp.install import AgentPrograms
from nekopower.acp.provider import AcpKindDriver
from nekopower.runtime.host import HostCallbacks
from nekopower.runtime.protocol import ModelConfig
from tests.unit.nekopower.fakes import Recorder
from tests.unit.nekopower.test_acp_driver import make_spec
from tests.unit.nekopower.test_acp_host_model import KEY, Service, service  # noqa: F401 - a fixture
from tests.unit.nekopower.test_acp_install_real import _alone

INTO = os.environ.get("NEKOPOWER_TEST_AGENT_INSTALL")
pytestmark = [pytest.mark.skipif(not INTO, reason="the programs themselves are not here"), pytest.mark.integration_serial]


@pytest.mark.parametrize(("name", "interface"), [
    ("opencode", "chat"), ("opencode", "messages"), ("claude-code", "messages"), ("claude-code", "the maker's own"),
])
async def test_it_asks_the_model_of_the_host_and_nobody_else(
    name: str, interface: str, tmp_path: Path, service: Service,  # noqa: F811
) -> None:
    kind = KINDS[name]
    # A key of the user's for another service: it would be taken for one more provider.
    environment = {**_alone(tmp_path / "home"), "OPENAI_API_KEY": "made-up", "OPENROUTER_API_KEY": "made-up"}
    events = Recorder()
    asked: list[dict[str, Any]] = []

    async def budget(_session_id: str, payload: dict[str, Any]) -> None:
        asked.append(payload)

    driver = AcpKindDriver(kind, search=[], environment=environment, programs=AgentPrograms(Path(INTO or "").resolve()))
    driver.accounts = AccountBook(tmp_path / "accounts", find=lambda _name: driver.finder.found(), environment=lambda: environment)
    runtime = driver.create(events, HostCallbacks(budget=budget))
    own = interface == "the maker's own"
    called = "claude-sonnet-4-5" if own else "vendor/the-model"
    model = ModelConfig(
        model=called, base_url=f"{service.url}/v1" if interface == "chat" else service.url, api_key=KEY,
        provider_type=None if interface == "chat" else "anthropic", api_protocol="claude" if own else None, context_window=64_000,
    )
    try:
        await runtime.start(make_spec(tmp_path, model=model, account=HOST))
        begun = await events.wait_for(lambda event: event["type"] in ("started", "error"), 90)
        assert begun["type"] == "started", begun
        await runtime.prompt("s1", "Say one word.")
        ended = await events.wait_ended("s1", 45)
        report = {
            "reason": ended["reason"], "error": ended.get("error"), "text": ended["text"], "budget": len(asked),
            "requests": [
                {"path": each["path"], "tools": len(each["body"].get("tools") or []), "roles": [m["role"] for m in each["body"]["messages"]],
                 "beta": each["headers"].get("anthropic-beta"), "most": each["body"].get("max_tokens") or each["body"].get("max_completion_tokens"),
                 "chars": len(json.dumps(each["body"]))}
                for each in service.asked
            ],
            "usage": len(events.of("usage")), "context": [(e["used"], e["window"]) for e in events.of("context")],
        }
        print(json.dumps(report, indent=1))
        assert ended["reason"] == "completed" and "written" in ended["text"]
        assert service.asked and all(each["body"]["model"] == called for each in service.asked)
        for body in (each["body"] for each in service.asked):
            # What it means to think is let through whole: the service refuses a request that may write less than that.
            most, thinks = body.get("max_tokens") or body.get("max_completion_tokens"), (body.get("thinking") or {}).get("budget_tokens", 0)
            assert most > thinks and (own or most <= 8_192)
        if not own:
            # Each knows how long a conversation with it may get, though it does not know the model.
            assert {event["window"] for event in events.of("context")} <= {64_000}
        assert len(events.of("usage")) == len(service.asked) == len(asked)
        kept = [path for base in ("home", "accounts") for path in (tmp_path / base).rglob("*") if path.is_file()]
        assert not [path for path in kept if KEY.encode() in path.read_bytes()]
    finally:
        await runtime.shutdown()
        await driver.accounts.close()


async def test_opencode_has_no_other_model_and_leaves_the_users_settings_to_the_commands_it_runs(tmp_path: Path) -> None:
    kind, ways = KINDS["opencode"], ways_of("opencode")
    theirs = {**_alone(tmp_path / "home"), "OPENAI_API_KEY": "made-up", "OPENCODE_DISABLE_MODELS_FETCH": "1"}
    # The user's own settings name one more provider, and which model is used by itself.
    settings = Path(theirs["XDG_CONFIG_HOME"]) / "opencode" / "opencode.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"model": "mine/theirs", "providers": {"mine": {
        "name": "Mine", "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": "http://127.0.0.1:9/v1", "apiKey": "made-up"}, "models": {"theirs": {"name": "theirs"}},
    }}}), encoding="utf-8")
    driver = AcpKindDriver(kind, search=[], environment=theirs, programs=AgentPrograms(Path(INTO or "").resolve()))
    # (Without that it leaves a service running in the background.)
    command = [*driver.finder.found().command, "models", "--standalone"]

    async def offered(environment: dict[str, str]) -> set[str]:
        process = await asyncio.create_subprocess_exec(
            *command, cwd=tmp_path, env=environment, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(process.communicate(), 60)
        assert process.returncode == 0, err.decode(errors="replace")[-800:]
        return {line.strip().split("/")[0] for line in out.decode(errors="replace").splitlines() if "/" in line}

    variables, more = ways.host_model.points(Forwarded(
        url="http://127.0.0.1:9/v1", token="a-token", model="the-model", interface="chat", window=64_000, output=8_192, anthropic=False,
    ))
    ours = {**host_environment(ways, theirs, tmp_path / "ours"), **variables}
    ours.update(kind.cautious.settings_in(ours, str(tmp_path), more))
    by_itself, with_ours = await asyncio.gather(offered(theirs), offered(ours))
    assert {"mine", "openai"} <= by_itself and with_ours == {"neko"}
    # Git, gh and the like find what the user set for them.
    assert ours["XDG_CONFIG_HOME"] == theirs["XDG_CONFIG_HOME"]
