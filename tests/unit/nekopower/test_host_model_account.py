"""The host around a session that uses the model the user set up with it, in the program of another maker.

Who may use it and when (the free model may not, for now), what is counted
and limited, and that who pays is decided in one place. The requests
themselves are in ``test_acp_host_model.py``.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from config import nekopower_settings
from nekopower import runtime_drivers
from nekopower.acp.accounts import (
    HOST, AccountWays, HostModelWay, KeyField, host_environment, host_model_refusal, interface_of, ways_of,
)
from nekopower.acp.catalog import KINDS, Detect, Kind
from nekopower.host.ledger.schema import SESSION_ROWS_PREFIX
from nekopower.host.task_agents.types import _USAGE_REASON, _shows_run_at_work
from nekopower.host.usage_board import UsageBoard
from nekopower.runtime_drivers import RUNTIME_BUILTIN, RUNTIME_DSH, spending_of
from tests.unit.nekopower.fake_kinds import REPORT, FakeKind
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, let_go, make_host, scripted_runtime, wait_status, wait_until
from tests.unit.nekopower.test_acp_host_model import KEY, Service, _points, service  # noqa: F401 - a fixture

pytestmark = pytest.mark.integration_serial

ROOT = Path(__file__).parents[3]
KIND = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="context")
WAYS = AccountWays(
    home={"FAKE_ACP_ACCOUNT": ""}, sign_in=("login",), key_fields=(KeyField("key", "FAKE_ACP_SEEN_KEY"),),
    host_model=HostModelWay(interfaces=("chat",), points=_points),
)


class At:
    def __init__(self, tmp_path: Path, url: str) -> None:
        self.driver = FakeKind(KIND, tmp_path, ways=WAYS, FAKE_ACP_STEPS=json.dumps(["ask", REPORT]))
        self.model: dict[str, Any] | None = {"model": "the-model", "api_key": KEY, "base_url": f"{url}/v1"}
        self.host: Any = None

    async def familiar(self, name: str, account: str | None = None) -> str:
        await wait_until(lambda: not self.host.task_agents.running, what="the session being released")
        made = await self.host.open_session("Lan", name, runtime="fake", **({"account": account} if account else {}))
        return made.get("session_id") or made["id"]

    async def worked(self, session_id: str, status: str = "done") -> Any:
        await wait_until(lambda: not self.host.task_agents.running, what="the session being released")
        return await wait_status(self.host, await self.host.commission_in_session(session_id, "tidy up"), status, timeout=30)


@pytest.fixture
async def at(tmp_path: Path, monkeypatch, service: Service) -> Any:  # noqa: F811
    made = At(tmp_path, service.url)
    shipped = runtime_drivers.shipped_drivers
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), made.driver))
    done = [call("report", {"status": "ready", "summary": "built in"}, "call-r"), finish("tool_calls")]

    async def model() -> dict[str, Any] | None:
        return dict(made.model) if made.model is not None else None

    made.host = make_host(
        tmp_path, None, runtime_factory=scripted_runtime(lambda spec: ScriptedLLM([list(done) for _ in range(4)])),
        task_agent_model=model, decision_llm=FakeDecisionLLM(),
    )
    yield made
    await let_go(made.host)
    await made.host.shutdown()


async def test_a_familiar_works_with_the_users_model_and_what_it_used_is_counted(at, service: Service) -> None:  # noqa: F811
    session_id = await at.familiar("Shop site", HOST)
    commission = await at.worked(session_id)
    assert commission.runtime == "fake" and len(service.asked) == 1
    kept = await at.host.ledger.get_session(session_id)
    assert kept.account == HOST and kept.requests == 1 and commission.requests == 1
    assert (commission.tokens_in, commission.tokens_cache_read, commission.tokens_out) == (10, 90, 7)
    meter = await UsageBoard(at.host).meter(session_id)
    assert meter["reports"] == "full" and meter["allowance"]["commission"]["used"] == 107
    overview = {item["kind"]: item for item in (await UsageBoard(at.host).overview())["kinds"]}
    assert overview["fake"]["reports"] == "full" and overview["fake"]["tokens"] == 107

    # Of one beside it that works on the user's own account there, nothing is counted.
    other = await at.familiar("Garden", "own")
    at.driver.environment["FAKE_ACP_STEPS"] = json.dumps([REPORT])
    assert (await at.worked(other)).requests == 0
    assert (await UsageBoard(at.host).meter(other))["reports"] != "full"


@pytest.mark.parametrize(("model", "code"), [
    ({"model": "free", "api_key": "free-access", "base_url": "https://free.test/v1"}, "host_model_free"),
    ({"model": "x", "api_key": KEY, "base_url": "https://a.test", "provider_type": "anthropic"}, "host_model_interface"),
    ({"model": "x", "api_key": KEY, "base_url": "https://a.test", "provider_type": "chatgpt"}, "host_model_chatgpt"),
    ({"model": "x", "api_key": KEY, "base_url": "https://google.test/v1beta", "api_protocol": "gemini"}, "host_model_gemini"),
    (None, "host_model_none"),
])
async def test_a_model_it_cannot_use_is_shown_with_why_and_not_the_one_a_new_one_gets(at, service: Service, model, code) -> None:  # noqa: F811
    session_id = await at.familiar("Shop site", HOST)
    await at.worked(session_id)
    accounts = at.host.accounts
    assert await accounts.default("fake") == HOST
    at.model = model
    row = (await accounts.listing("fake"))["accounts"][-1]
    assert (row["id"], row["login"], row["code"], row["model"]) == (HOST, "host", code, (model or {}).get("model"))
    assert not any(row["can"].values())
    # Whoever is made now gets the user's own sign-in; it cannot be named either.
    assert await accounts.default("fake") == "own"
    with pytest.raises(runtime_drivers.AccountRefused) as refused:
        await accounts.check_named("fake", HOST)
    assert refused.value.code == code
    # One that was begun with it does not go over to another by itself: it waits, and says why.
    commission = await at.worked(session_id, "blocked")
    kept = await at.host.ledger.get_session(session_id)
    assert (kept.runtime, kept.account) == ("fake", HOST) and len(service.asked) == 1
    stuck = await at.host.task_agents.stuck_on_runtime(commission)
    assert (stuck["code"], stuck["account"]["id"]) == (code, HOST)


async def test_where_nobody_is_signed_in_the_users_model_is_what_a_new_one_gets(at) -> None:
    accounts = at.host.accounts
    assert await accounts.default("fake") == "own" and (await accounts.summary("fake"))["signed_in"] == "yes"
    await at.driver.accounts.note_used("fake", "own")
    await at.driver.accounts.note_not_signed_in("fake", "own")
    assert await accounts.default("fake") == HOST
    # Nor in to the one registered with us, though that was used last.
    work = (await at.driver.accounts.add_key("fake", {"key": "a key"}, name="work")).id
    await at.driver.accounts.note_used("fake", work)
    assert await accounts.default("fake") == work
    await at.driver.accounts.note_not_signed_in("fake", work)
    assert await accounts.default("fake") == HOST
    await at.driver.accounts.note_used("fake", "own")
    await at.driver.accounts.note_not_signed_in("fake", "own")
    at.model = {"model": "free", "api_key": "free-access", "base_url": "https://free.test/v1"}
    assert await accounts.default("fake") == "own" and (await accounts.summary("fake"))["signed_in"] == "no"


async def test_the_users_model_is_the_one_used_last_only_where_the_user_took_it(at) -> None:
    accounts, book = at.host.accounts, at.driver.accounts

    async def signed_in(state: str) -> None:
        await book._update("fake", "own", lambda now: dataclasses.replace(now, state=state))

    # Taken by itself, as nobody is signed in: it goes as soon as somebody is.
    await signed_in("needs_login")
    session_id = await at.familiar("Shop site")
    await at.worked(session_id)
    assert (await at.host.ledger.get_session(session_id)).account == HOST and await accounts.default("fake") == HOST
    await signed_in("ok")
    assert await accounts.default("fake") == "own"
    # Likewise where a page put it there, as no other could be used.
    await wait_until(lambda: not at.host.task_agents.running, what="the session being released")
    await at.host.open_session("Lan", "Garden", runtime="fake", account=HOST, account_unasked=True)
    assert await accounts.default("fake") == "own"
    # The user took it: from then on it is, until they take another.
    await at.host.open_session("Lan", "Attic", runtime="fake", account=HOST)
    assert await accounts.default("fake") == HOST
    at.driver.environment["FAKE_ACP_STEPS"] = json.dumps([REPORT])
    await at.worked(await at.familiar("Cellar", "own"))
    assert await accounts.default("fake") == "own"


async def test_before_a_request_is_sent_on_the_host_says_that_the_user_is_to_be_asked_and_asks_nobody(at, monkeypatch) -> None:
    host = at.host
    session_id = await at.familiar("Shop site", HOST)
    at.driver.environment["FAKE_ACP_STEPS"] = json.dumps(["ask", "sleep 30"])
    commission_id = await host.commission_in_session(session_id, "tidy up")
    agents = host.task_agents
    await wait_until(lambda: any(row["status"] == 200 for row in at.driver.record("model-answer")), what="the first request")
    assert not await agents._cb_budget(session_id, {"forwarded": True})
    asked: list[Any] = []

    async def ask(*args: Any, **more: Any) -> Any:
        asked.append(more.get("detail"))
        raise AssertionError("nobody is asked while a request waits")

    monkeypatch.setattr(host.permissions, "ask_each_time", ask)
    # It used 107 by now.
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 100)
    assert await agents._cb_budget(session_id, {"forwarded": True}) == {"ask": True} and asked == []
    # Now they are, no request waiting for it, and allow no more: it is told to hand over, in so many requests.
    # Not before what is being merged into the directory it works in is through; no request waits for that.
    landing: list[str] = []

    async def pause(session: str) -> None:
        landing.append(session)

    monkeypatch.setattr(agents, "_pause_for_landing", pause)

    async def refuses(*args: Any, **more: Any) -> Any:
        asked.append(more.get("detail"))
        return SimpleNamespace(allow=False)

    monkeypatch.setattr(host.permissions, "ask_each_time", refuses)
    left = nekopower_settings.TASK_AGENT_USAGE_WIND_UP_REQUESTS
    assert f"{left}" in (await agents._cb_budget(session_id, {"forwarded": True, "ask": True}))["notice"] and len(asked) == 1
    assert landing == [session_id]
    # A session of it that was not told (the host has started again) is, before it makes any.
    assert f"{left}" in (await agents._cb_budget(session_id, {"forwarded": True, "told": False}))["notice"]
    # It has all of those, and not one more.
    answers = [await agents._cb_budget(session_id, {"forwarded": True, "told": True}) for _ in range(left + 1)]
    assert answers == [None] * left + [{"stop": True}]
    # And it is said that it used what it may, not that it took too long.
    assert (await wait_status(host, commission_id, "blocked")).status_reason == _USAGE_REASON
    assert landing == [session_id]


async def test_a_request_that_is_late_to_be_refused_does_not_give_back_those_that_were_made(at, monkeypatch) -> None:
    host = at.host
    session_id = await at.familiar("Shop site", HOST)
    at.driver.environment["FAKE_ACP_STEPS"] = json.dumps(["ask", "sleep 30"])
    commission_id = await host.commission_in_session(session_id, "tidy up")
    agents = host.task_agents
    await wait_until(lambda: any(row["status"] == 200 for row in at.driver.record("model-answer")), what="the first request")
    assert not await agents._cb_budget(session_id, {"forwarded": True, "told": False})
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 100)

    async def refuses(*_args: Any, **_more: Any) -> Any:
        return SimpleNamespace(allow=False)

    monkeypatch.setattr(host.permissions, "ask_each_time", refuses)
    standing_over, reading, go_on = agents._usage_standing_over, asyncio.Event(), asyncio.Event()

    async def slowly(*args: Any) -> Any:
        found = await standing_over(*args)
        if not reading.is_set():
            reading.set()
            await go_on.wait()
        return found

    monkeypatch.setattr(agents, "_usage_standing_over", slowly)
    # Two came to the limit at once, and one of them is slow to hear of it.
    late = asyncio.ensure_future(agents._cb_budget(session_id, {"forwarded": True, "told": False}))
    await reading.wait()
    assert "notice" in await agents._cb_budget(session_id, {"forwarded": True, "ask": True})
    assert await agents._cb_budget(session_id, {"forwarded": True, "told": True}) is None
    left = agents._sessions[commission_id].wind_up_left
    go_on.set()
    await late
    assert left == nekopower_settings.TASK_AGENT_USAGE_WIND_UP_REQUESTS - 1 == agents._sessions[commission_id].wind_up_left
    # (It is at work still.)
    await host.shutdown()


async def test_what_was_left_to_hand_over_with_is_read_once_though_several_requests_look_for_it(at, monkeypatch) -> None:
    host = at.host
    session_id = await at.familiar("Shop site", HOST)
    at.driver.environment["FAKE_ACP_STEPS"] = json.dumps(["ask", "sleep 30"])
    commission_id = await host.commission_in_session(session_id, "tidy up")
    agents = host.task_agents
    await wait_until(lambda: any(row["status"] == 200 for row in at.driver.record("model-answer")), what="the first request")
    # As a host finds it that was started again while it was handing over.
    await host.ledger.set_usage_wind_up(commission_id, 4)
    session = agents._sessions[commission_id]
    session.wind_up_left, session.wind_up_hydrated = None, False
    get, reading, go_on = host.ledger.get, asyncio.Event(), asyncio.Event()

    async def slowly(*args: Any) -> Any:
        found = await get(*args)
        if not reading.is_set():
            reading.set()
            await go_on.wait()
        return found

    monkeypatch.setattr(host.ledger, "get", slowly)
    late = asyncio.ensure_future(agents._hydrate_wind_up_left(commission_id, session))
    await reading.wait()
    assert await agents._hydrate_wind_up_left(commission_id, session) and session.wind_up_left == 4
    await agents._wind_up_step(session)
    go_on.set()
    assert await late and session.wind_up_left == agents._winding_up[commission_id] == 3
    await host.shutdown()


async def test_the_host_shuts_down_while_the_user_is_asked_whether_it_may_use_more(at, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 100)
    session_id = await at.familiar("Shop site", HOST)
    at.driver.environment["FAKE_ACP_STEPS"] = json.dumps(["ask", "ask", REPORT])
    await wait_status(at.host, await at.host.commission_in_session(session_id, "tidy up"), "waiting_user", timeout=30)
    await asyncio.wait_for(at.host.shutdown(), 15)


async def test_what_a_request_used_is_booked_after_its_run_too_and_begins_none(at) -> None:
    waits = "host report " + json.dumps({"status": "waiting", "summary": "Which colour?"})
    at.driver.environment["FAKE_ACP_STEPS"] = json.dumps([waits])
    session_id = await at.familiar("Shop site", HOST)
    commission = await at.worked(session_id, "waiting_user")
    agents = at.host.task_agents
    session = agents._sessions[commission.id]
    await wait_until(lambda: session.turn_id is None, what="its run being over")
    # (As one is that waits for what it started.)
    session.idle = True
    # What it left running was answered only now.
    await agents._handle({"type": "usage", "session_id": session_id, "input": 10, "output": 7, "forwarded": True})
    assert session.idle and session.turn_id is None
    kept = await at.host.ledger.get(commission.id)
    assert (kept.requests, kept.tokens_in, kept.tokens_out) == (1, 10, 7)
    assert not _shows_run_at_work({"type": "usage", "forwarded": True}) and _shows_run_at_work({"type": "usage"})
    # (It waits for the user still.)
    await at.host.shutdown()


async def test_what_is_under_way_as_the_work_is_done_is_booked_to_it_and_not_to_the_next(at, service: Service) -> None:  # noqa: F811
    # Something it left running has asked, and is not answered yet as it says it is done.
    service.seconds = 2
    at.driver.environment["FAKE_ACP_STEPS"] = json.dumps(["ask-later 0", "sleep 0.5", REPORT])
    session_id = await at.familiar("Shop site", HOST)
    first = await at.worked(session_id)
    at.driver.environment["FAKE_ACP_STEPS"] = json.dumps([REPORT])
    second = await at.worked(session_id)
    await wait_until(lambda: not at.host.task_agents.running, what="the session being released")
    booked = [await at.host.ledger.get(each.id) for each in (first, second)]
    assert len(service.asked) == 1 and [each.requests for each in booked] == [1, 0]
    assert booked[0].tokens_in > 0


async def test_what_another_program_said_of_the_context_is_not_told_of_one_that_works_in_the_built_in_runtime(at) -> None:
    session_id = await at.familiar("Shop site", HOST)
    await at.worked(session_id)
    ledger, board = at.host.ledger, UsageBoard(at.host)
    await ledger.append_event(f"{SESSION_ROWS_PREFIX}{session_id}", "context", {"used": 150_000, "window": 200_000})
    assert (await board.meter(session_id))["context"]["used"] == 150_000
    # Gone over to the built-in one since.
    await ledger.update_session(session_id, runtime=RUNTIME_BUILTIN, account="")
    assert ((await board.meter(session_id))["context"] or {}).get("used") != 150_000


# -- who pays, and what is told of it: one place decides ---------------------------------


def test_who_pays_and_what_is_told_goes_by_the_kind_and_the_account() -> None:
    told = {
        (name, account): (spending_of(name, account).route, spending_of(name, account).usage)
        for name in ("", RUNTIME_BUILTIN, RUNTIME_DSH, *KINDS, "nobody-knows") for account in ("", "own", "acc_00000001", HOST)
    }
    for (name, account), spending in told.items():
        if account == HOST:
            assert spending == ("forwarded", "full")
        elif name in ("", RUNTIME_BUILTIN):
            assert spending == ("host", "full")
        elif name == RUNTIME_DSH:
            assert spending == ("forwarded", "full")
        else:
            assert spending[0] == "own" and spending[1] in ("context", "none"), name


def test_what_opencode_runs_finds_the_users_settings_of_other_programs(tmp_path: Path) -> None:
    had = {"XDG_CONFIG_HOME": "theirs", "XDG_CACHE_HOME": "theirs", "OPENCODE_CONFIG_DIR": "theirs", "OPENAI_API_KEY": "theirs"}
    given = host_environment(ways_of("opencode"), had, tmp_path)
    assert {name: given[name] for name in had} == {**had, "OPENCODE_CONFIG_DIR": str(tmp_path / "config")}


def test_a_model_in_geminis_own_interface_is_refused_with_the_way_out_each_kind_has() -> None:
    model = {"model": "x", "api_key": KEY, "base_url": "https://google.test/v1beta", "api_protocol": "gemini"}
    assert {name: host_model_refusal(ways_of(name).host_model, model, free=False) for name in ("opencode", "claude-code")} == {
        "opencode": "host_model_gemini", "claude-code": "host_model_interface",
    }


@pytest.mark.parametrize(("dialect", "url", "interface"), [
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/", "chat"), ("gemini", "https://google.test/v1beta", None),
    ("qwen", "https://a.test/v1", "chat"), (None, "http://127.0.0.1:1234/v1", "chat"), ("claude", "https://api.anthropic.com/v1", "messages"),
    ("kimi_code", "https://api.kimi.com/coding", "messages"), ("anthropic", "https://a.test", "messages"),
])
def test_what_a_model_is_asked_in_goes_by_what_the_user_chose(dialect: str | None, url: str, interface: str | None) -> None:
    assert interface_of(None, dialect, url) == interface


def test_only_the_kinds_that_were_tried_can_use_the_users_model() -> None:
    assert {name: ways_of(name).host_model.interfaces for name in KINDS if ways_of(name) and ways_of(name).host_model} == {
        "claude-code": ("messages",), "opencode": ("chat", "messages"),
    }


def test_nobody_decides_who_pays_or_what_is_told_but_the_one_function() -> None:
    """``.usage`` and ``.model_route`` of what a kind can do say nothing of one of its sessions: that is ``spending_of``."""
    # Where a kind says it, where the one function reads it, and what else is called so.
    left = {"nekopower/runtime_drivers.py", "nekopower/acp/provider.py", "nekopower/dsh/provider.py"}
    found: list[str] = []
    for path in sorted((ROOT / "nekopower").rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if name in left:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr == "model_route":
                found.append(f"{name}:{node.lineno}")
            if isinstance(node, ast.Compare) and any(
                isinstance(side, ast.Attribute) and side.attr == "usage" for side in (node.left, *node.comparators)
            ) and any(isinstance(side, ast.Constant) and side.value in ("full", "context", "none") for side in (node.left, *node.comparators)):
                found.append(f"{name}:{node.lineno}")
    assert found == []
