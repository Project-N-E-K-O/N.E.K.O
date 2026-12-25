"""How each kind is given an account of its own, and what its agent says of it (``nekopower/acp/accounts.py``, ``standing.py``)."""

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from nekopower.acp.accounts import AccountRefused, environment_of, key_of, ways_of
from nekopower.acp.catalog import CATALOG
from nekopower.acp.connection import AcpError
from nekopower.acp.standing import Identity, ask, back_at, quota_gone, read_auth, read_quota

FAKE = Path(__file__).with_name("fake_acp.py")


@pytest.mark.parametrize("kind", CATALOG, ids=lambda kind: kind.id)
def test_every_kind_is_pointed_at_a_directory_by_the_variable_it_is_known_by(kind) -> None:
    ways = ways_of(kind.id)
    # (Nothing points Antigravity at another directory: it has the user's own sign-in, and no account besides.)
    assert ways is not None and (kind.config_home in ways.home if kind.config_home else not ways.home)
    # A variable that is set for the account is not among those taken away for it.
    assert not set(ways.home) & set(ways.overrides)
    if ways.subscription == "many":
        assert ways.sign_in or ways.sign_in_then


def test_what_the_user_set_for_all_programs_does_not_go_before_the_account(tmp_path: Path) -> None:
    given = {
        "PATH": "somewhere", "ANTHROPIC_API_KEY": "the user's", "ANTHROPIC_BASE_URL": "http://elsewhere",
        "CLAUDECODE": "1", "CLAUDE_CONFIG_DIR": "the user's own",
    }
    if os.name == "nt":
        given["Anthropic_Auth_Token"] = "in another case"
    environment = environment_of(ways_of("claude-code"), given, tmp_path / "acc")
    assert environment == {"PATH": "somewhere", "CLAUDE_CONFIG_DIR": str(tmp_path / "acc")}


def test_opencode_keeps_the_settings_of_the_user(tmp_path: Path) -> None:
    environment = environment_of(ways_of("opencode"), {"XDG_CONFIG_HOME": "the user's", "XDG_DATA_HOME": "x"}, tmp_path)
    assert environment == {
        "XDG_CONFIG_HOME": "the user's", "XDG_DATA_HOME": str(tmp_path / "data"), "XDG_STATE_HOME": str(tmp_path / "state"),
    }


def test_a_key_goes_where_its_provider_is_asked_with_it(tmp_path: Path) -> None:
    claude = ways_of("claude-code")
    direct = environment_of(claude, {}, tmp_path, {"key": "k"})
    assert direct == {"CLAUDE_CONFIG_DIR": str(tmp_path), "ANTHROPIC_API_KEY": "k"}
    elsewhere = environment_of(claude, {}, tmp_path, {"key": "k", "base_url": "http://127.0.0.1:9", "model": "m"})
    assert elsewhere == {
        "CLAUDE_CONFIG_DIR": str(tmp_path), "ANTHROPIC_AUTH_TOKEN": "k",
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "ANTHROPIC_MODEL": "m",
    }
    codex = environment_of(ways_of("codex"), {"OPENAI_API_KEY": "the user's"}, tmp_path, {"key": "k"})
    assert codex["CODEX_API_KEY"] == "k" and "api-key" in codex["DEFAULT_AUTH_REQUEST"] and "OPENAI_API_KEY" not in codex


@pytest.mark.parametrize(("given", "code", "field"), [
    ({}, "account_key_missing", "key"),
    ({"key": "  "}, "account_key_missing", "key"),
    ({"key": 7}, "bad_text", "key"),
    ({"key": "a\nb"}, "bad_text", "key"),
    ({"key": "k" * 5000}, "bad_text", "key"),
    ({"key": "k", "base_url": "ftp://x"}, "account_bad_url", "base_url"),
    ({"key": "k", "base_url": "example.com"}, "account_bad_url", "base_url"),
])
def test_what_is_filled_in_for_a_key_is_checked(given: dict[str, Any], code: str, field: str) -> None:
    with pytest.raises(AccountRefused) as refused:
        key_of(ways_of("claude-code"), given)
    assert (refused.value.code, refused.value.more) == (code, {"field": field})


def test_a_key_is_changed_field_by_field_and_a_service_on_the_users_own_network_will_do() -> None:
    claude = ways_of("claude-code")
    had = key_of(claude, {"key": " k ", "base_url": "http://192.168.1.4:8080/v1", "model": "m"})
    assert had == {"key": "k", "base_url": "http://192.168.1.4:8080/v1", "model": "m"}
    assert key_of(claude, {"key": "new", "model": ""}, had=had) == {"key": "new", "base_url": "http://192.168.1.4:8080/v1"}
    with pytest.raises(AccountRefused, match="account_key_unsupported"):
        key_of(ways_of("opencode"), {"key": "k"})


# What the two adapters that were tried answer, with made-up people.
CLAUDE_SAYS = {"state": "authenticated", "accounts": [{
    "label": "Claude Max", "active": True, "email": "a@example.com", "organization": "Ada's Organization",
}]}
CODEX_QUOTA = {"pools": [{
    "poolId": "codex", "label": "Codex", "state": "available", "meters": [
        {"meterId": "primary", "usedPercent": 41.96, "window": "PT5H", "resetsAt": "2026-12-24T10:00:00Z", "status": "ok"},
        {"meterId": "credits", "used": 5, "limit": 20, "unit": "credits"},
        {"label": "of no id"},
    ],
}, "nonsense", {"poolId": "other", "state": "on fire", "meters": None}]}


def test_who_is_signed_in_is_read_as_the_protocol_has_it() -> None:
    assert read_auth(CLAUDE_SAYS) == (
        "ok", Identity(email="a@example.com", organization="Ada's Organization", label="Claude Max"),
    )
    two = {"state": "authenticated", "accounts": [{"label": "one"}, {"label": "two", "active": True, "_meta": {"x": {"plan": "Pro"}}}]}
    assert read_auth(two) == ("ok", Identity(label="two", plan="Pro"))
    assert read_auth({"state": "unauthenticated"}) == ("needs_login", None)
    # Whoever is named beside that is not signed in.
    assert read_auth({"state": "unauthenticated", "accounts": [{"email": "a@example.com"}]}) == ("needs_login", None)
    assert read_auth({"state": "not_required"}) == ("ok", None)
    for nothing in ({"state": "unknown"}, {"state": ["authenticated"]}, {}, None, {"state": "a new word", "accounts": [{}]}):
        assert read_auth(nothing) == ("unknown", None)


def test_what_is_left_is_read_as_the_protocol_has_it() -> None:
    pools = read_quota(CODEX_QUOTA)
    # Of "other" nothing can be read but its name: left out.
    assert [pool["id"] for pool in pools] == ["codex"]
    first, second = pools[0]["meters"]
    assert first == {
        "id": "primary", "label": None, "used_percent": 42.0, "window": "PT5H", "resets_at": 1798106400.0, "status": "ok",
    }
    assert second["used_percent"] == 25.0 and second["status"] is None
    for nothing in (None, {}, {"pools": []}, {"pools": "x"}):
        assert read_quota(nothing) is None


def test_an_account_with_nothing_left_is_told_from_other_errors() -> None:
    assert quota_gone(AcpError(-32003, "x", {"resetsAt": "2026-12-24T10:00:00Z"})) == {"resets_at": 1798106400.0}
    assert quota_gone(AcpError(-32003, "x")) == {"resets_at": None}
    assert quota_gone(AcpError(-32000, "x", {"resetsAt": "2026-12-24T10:00:00Z"})) is None


@pytest.mark.parametrize(("left", "right", "same", "other"), [
    ({"email": "a@x"}, {"email": "A@X"}, True, False),
    ({"email": "a@x"}, {"email": "b@x"}, False, True),
    # One address, a personal account and a company's.
    ({"email": "a@x", "organization": "One"}, {"email": "a@x", "organization": "Two"}, False, True),
    # Neither the same for sure, nor another for sure: a plan can change.
    ({"email": "a@x", "plan": "Plus"}, {"email": "a@x", "plan": "Pro"}, False, False),
    ({"label": "API key"}, {"label": "API key"}, False, False),
])
def test_one_person_is_told_from_another_only_where_that_is_certain(left, right, same, other) -> None:
    left, right = Identity(**left), Identity(**right)
    assert left.is_same_as(right) is right.is_same_as(left) is same
    assert left.is_other_than(right) is right.is_other_than(left) is other
    assert not left.is_same_as(None) and not left.is_other_than(None)


@pytest.mark.integration_serial
async def test_an_agent_is_asked_and_ended_and_one_that_knows_no_answer_is_no_error(tmp_path: Path) -> None:
    home = tmp_path / "home"
    signed_in = tmp_path / "account"
    signed_in.mkdir()
    (signed_in / "who.json").write_text('{"state": "authenticated", "accounts": [{"email": "a@example.com"}]}', encoding="utf-8")
    (signed_in / "quota.json").write_text(
        '{"pools": [{"poolId": "p", "state": "available", "meters": []}]}', encoding="utf-8",
    )
    environment = {**os.environ, "FAKE_ACP_HOME": str(home)}

    async def said(**more: str) -> Any:
        return await ask(
            (sys.executable, str(FAKE)), cwd=str(tmp_path), env={**environment, **more}, quota=True, now=5.0, timeout=30.0,
        )

    known = await said(FAKE_ACP_ACCOUNT=str(signed_in))
    assert known.state == "ok" and known.identity == Identity(email="a@example.com")
    assert known.quota == {"read_at": 5.0, "pools": [{"id": "p", "label": None, "state": "available", "meters": []}]}
    nobody = await said(FAKE_ACP_ACCOUNT=str(tmp_path / "empty"))
    assert (nobody.state, nobody.identity, nobody.quota) == ("needs_login", None, None)
    assert (await said()).state == "unknown"
    # No session is opened for it: nothing of the account is used.
    assert "session/new" not in (home / "fake-record.jsonl").read_text(encoding="utf-8")

    gone = await ask((str(tmp_path / "no such program"),), cwd=str(tmp_path), env=environment, quota=True, now=1.0, timeout=5.0)
    assert gone.state == "unknown"


def test_when_there_is_something_left_again_goes_by_the_plan_where_that_is_used_up() -> None:
    def pool(name: str, at: float | None, state: str = "exhausted") -> dict[str, Any]:
        return {"id": name, "label": None, "state": state, "meters": [{"id": "m", "status": "exceeded" if state == "exhausted" else "ok", "resets_at": at}]}

    # Of some models only, or paid beside it: back later, or never said when.
    assert back_at([pool("seven_day_fable", 900.0), pool("plan", 500.0), pool("extra_usage", None)]) == 500.0
    assert back_at([pool("codex", 500.0), pool("credits", None)]) == 500.0
    # Where there is something left of the plan, it was that of those models that ran out.
    assert back_at([pool("plan", 500.0, "available"), pool("seven_day_fable", 900.0)]) == 900.0
    assert back_at([pool("of-another-maker", 700.0)]) == 700.0 and back_at(None) is None
