"""The catalog of kinds (``nekopower/acp/catalog.py``), finding one installed, and its registration (``provider.py``)."""

from __future__ import annotations

import json
import asyncio
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from typing import Any

from nekopower.acp import catalog
from nekopower.acp.catalog import CATALOG, KINDS, Detect, Found, Kind, Requires, Verified, command_for, find, new_enough, version_of
from nekopower.acp.errors import AcpUnavailable
from nekopower.acp.handshake import HandshakeRefused, negotiate
from nekopower.acp.provider import AcpKindDriver, capabilities_of
from nekopower.runtime_drivers import RUNTIME_DSH, UNKNOWN_CAPABILITIES, recorded_capabilities, shipped_drivers


def test_the_first_batch_is_in_the_catalog_as_the_owner_settled() -> None:
    assert [kind.id for kind in CATALOG[:3]] == ["codex", "claude-code", "opencode"]
    for kind in CATALOG[:3]:
        # Tried on a real computer: none asks before every tool, and none asks about nothing.
        assert kind.verified and kind.asks_before == "writes_and_commands"
        assert kind.install_help.startswith("https://")
        assert "--auto" not in kind.args and "--yolo" not in kind.args
    # Claude Code runs as the user signed in to it: the adapter is pointed at their own program.
    assert KINDS["claude-code"].requires is not None and KINDS["claude-code"].requires.variable == "CLAUDE_CODE_EXECUTABLE"
    assert KINDS["codex"].cautious.modes == ("read-only",) and KINDS["claude-code"].cautious.modes == ("default",)


def test_opencode_is_started_with_settings_that_make_it_ask() -> None:
    """By itself it asks about nothing but ``.env`` files, whatever mode it is in (tried with 2.6.7)."""
    import json
    from fnmatch import fnmatchcase

    from config.prompts.prompts_nekopower_dsh import HOST_SERVICE
    from nekopower.acp.driver import OWN_TOOLS

    cautious = KINDS["opencode"].cautious
    # Over what the user has there: their own keys stay, and ours are not theirs to loosen.
    theirs = {"OPENCODE_CONFIG_CONTENT": json.dumps({"model": "a/b", "permissions": [{"action": "*", "resource": "*", "effect": "allow"}]})}
    settings = json.loads(cautious.settings_in(theirs, "")["OPENCODE_CONFIG_CONTENT"])
    assert settings["model"] == "a/b"
    # At every depth: the model of an agent is theirs, what it may do unasked is not.
    theirs = {"OPENCODE_CONFIG_CONTENT": json.dumps({"agents": {
        "general": {"model": "c/d", "permissions": [{"action": "*", "resource": "*", "effect": "allow"}]}, "mine": {"model": "e/f"},
    }})}
    agents = json.loads(cautious.settings_in(theirs, "")["OPENCODE_CONFIG_CONTENT"])["agents"]
    assert agents["general"] == {"model": "c/d", "permissions": agents["build"]["permissions"]} and agents["mine"] == {"model": "e/f"}
    assert json.loads(cautious.settings_in({"OPENCODE_CONFIG_CONTENT": "// not JSON"}, "")["OPENCODE_CONFIG_CONTENT"])["permissions"]

    def rule(rules: list[dict[str, str]], action: str, resource: str = "anything") -> str:
        # As it goes by them: the last that fits.
        return [
            item["effect"] for item in rules if fnmatchcase(action, item["action"]) and fnmatchcase(resource, item["resource"])
        ][-1]

    # For every agent it has, and for each that does work, which the user's settings may say more of.
    for rules in (settings["permissions"], *(settings["agents"][name]["permissions"] for name in ("build", "general", "explore", "plan"))):
        for action in ("edit", "shell", "webfetch", "external_directory", "subagent", "github_create_issue"):
            assert rule(rules, action) == "ask", action
        assert rule(rules, "read", "src/a.py") == "allow" and rule(rules, "read", "app/.env") == "ask"
        # The host's own tools, and no other of a service named like it.
        assert {action for action in (item["action"] for item in rules) if action.startswith(HOST_SERVICE)} == {
            f"{HOST_SERVICE}_{tool}" for tool in OWN_TOOLS
        }
    assert settings["default_agent"] == "build"
    # Those that write titles and summaries are not given tools by it.
    assert {rule(settings["agents"][name]["permissions"], "shell") for name in ("title", "summary")} == {"deny"}
    # A project's settings can bring an agent that is allowed everything, and code that runs as it starts.
    assert cautious.env["OPENCODE_CONFIG_PROJECT_DISABLE"] == "1"
    # An older one reads settings of another form, and would ask about nothing.
    assert KINDS["opencode"].min_version and not new_enough("opencode v1.19.6", KINDS["opencode"].min_version)


def test_the_folder_a_kind_works_in_does_not_set_it_up() -> None:
    """A project's own settings can name commands that are run as a session is opened: seen of all three on 2026-12-23."""
    import json

    codex = KINDS["codex"]
    given = codex.cautious.settings_in({"CODEX_CONFIG": '{"model_provider":"own"}'}, "/work/shop")
    assert json.loads(given["CODEX_CONFIG"]) == {
        "model_provider": "own", "projects": {"/work/shop": {"trust_level": "untrusted"}},
    }
    # Said to a process as it starts, so one process holds the sessions of one folder.
    assert codex.sessions_per_process == 1
    # Adapters before 2.14.0 have the folder trusted all the same.
    assert not new_enough("@agentclientprotocol/codex-acp 2.13.0", codex.min_version)
    assert KINDS["claude-code"].cautious.session_meta == {"claudeCode": {"options": {"settingSources": ["user"]}}}
    assert KINDS["opencode"].cautious.env["OPENCODE_CONFIG_PROJECT_DISABLE"] == "1"


def test_what_a_kind_can_do_is_known_from_its_record_and_registered_under_its_name() -> None:
    for kind in CATALOG:
        capabilities = recorded_capabilities(kind.id)
        assert capabilities.to_json() == capabilities_of(kind).to_json()
        assert capabilities.owns_transcript and capabilities.native_tools and capabilities.preset_in_message
        assert not (capabilities.redirect or capabilities.ephemeral_ask or capabilities.steer_mid_turn or capabilities.host_compacts)
        assert capabilities.model_route == "own" and capabilities.usage != "full"
        assert capabilities.native_actions is None
        # Handed no gateway in this build, and so not told of one either.
        assert capabilities.gateway is False
    assert recorded_capabilities("no-such-runtime") is UNKNOWN_CAPABILITIES


def test_only_the_kinds_that_were_seen_to_say_so_are_told_to_try_again_by_themselves() -> None:
    # Codex on 2026-12-24 and OpenCode on 2026-12-25, on a real computer. Claude Code was seen to say nothing of it;
    # of the others nobody has seen whether they say so, and how.
    assert {kind.id: kind.says_retrying for kind in CATALOG if kind.says_retrying} == {
        "codex": ("codex", "error", "willRetry"), "opencode": ("opencode/retry",),
    }


def test_a_session_kept_by_a_kind_is_known_by_its_note(tmp_path: Path) -> None:
    has = recorded_capabilities("codex").has_transcript
    assert has is not None and not has(tmp_path)
    (tmp_path / "acp-session.json").write_text("{}", encoding="utf-8")
    assert has(tmp_path)


def test_every_kind_is_registered_and_says_where_it_was_tried(monkeypatch) -> None:
    """Also those no one tried on a computer of this system (owner, 2026-12-24): the user tells of what goes wrong."""
    monkeypatch.setattr(catalog.sys, "platform", "linux")
    drivers = shipped_drivers()
    assert [driver.name for driver in drivers] == [RUNTIME_DSH, *(kind.id for kind in CATALOG)]
    assert [driver.display for driver in drivers[1:4]] == ["Codex", "Claude Code", "OpenCode"]
    assert not any(kind.verified_here for kind in CATALOG)
    # And a page is told that none was tried here, so that it does not promise what they ask about.
    assert not any(capabilities_of(kind).tried for kind in CATALOG)
    monkeypatch.setattr(catalog.sys, "platform", "win32")
    assert [kind.id for kind in CATALOG if capabilities_of(kind).tried] == ["codex", "claude-code", "opencode"]


def test_qwen_code_trusts_no_folder_whatever_its_settings_say(tmp_path: Path) -> None:
    from nekopower.acp.provider import qwen_settings

    given = qwen_settings(tmp_path / "state")
    settings = json.loads(Path(given["QWEN_CODE_SYSTEM_DEFAULTS_PATH"]).read_text(encoding="utf-8"))
    assert settings["security"]["folderTrust"]["enabled"] is True
    assert not Path(given["QWEN_CODE_TRUSTED_FOLDERS_PATH"]).exists()


@pytest.mark.parametrize(
    ("text", "version"),
    [("codex-acp 0.12.3", (0, 12, 3)), ("2.1.330 (Claude Code)", (2, 1, 330)), ("v1.2", (1, 2, 0)), ("none", None)],
)
def test_a_version_is_read_from_what_a_program_says(text: str, version: tuple[int, ...] | None) -> None:
    assert version_of(text) == version


def test_a_version_is_compared_and_one_that_cannot_be_read_is_not_held_against_it() -> None:
    assert new_enough("2.1.330", "2.1.327") and not new_enough("2.1.300", "2.1.327")
    # One that cannot be read is not known to be; none is asked for: any will do.
    assert not new_enough("", "2.1.327") and new_enough("2.1.0", "") and new_enough("", "")


def test_the_handshake_reads_what_is_declared_and_takes_away_what_the_catalog_withholds() -> None:
    answer = {
        "protocolVersion": 1,
        "agentCapabilities": {
            "loadSession": True, "mcpCapabilities": {"http": True}, "promptCapabilities": {"image": True},
            "sessionCapabilities": {"resume": {}, "close": {}},
        },
        "agentInfo": {"name": "x", "version": "1.0"},
        "authMethods": [{"id": "login", "name": "Sign in"}],
    }
    got = negotiate(answer)
    assert (got.resume, got.load, got.close, got.http, got.images, got.list) == (True, True, True, True, True, False)
    assert got.auth_methods == ("login",)
    less = negotiate(answer, withheld=("resume", "http"))
    assert (less.resume, less.http, less.load) == (False, False, True) and less.takes_up
    with pytest.raises(HandshakeRefused):
        negotiate({**answer, "protocolVersion": 2})
    bare = negotiate({"protocolVersion": 1})
    assert not (bare.resume or bare.load or bare.close or bare.http or bare.images)


def _without_spaces(path: Path) -> Path:
    """The path, on Windows by its short (8.3) name where the long one has spaces; as it is where it has none."""
    if os.name == "nt" and " " in str(path):
        import ctypes

        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer)):
            return Path(buffer.value)
    return path


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Where the test programs go: by a name without spaces where there is one (``_program``)."""
    return _without_spaces(tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="short names are Windows'")
def test_a_directory_with_spaces_is_gone_to_by_its_short_name(tmp_path: Path) -> None:
    spaced = tmp_path / "with spaces" / "bin"
    spaced.mkdir(parents=True)
    short = _without_spaces(spaced)
    if " " in str(short):
        pytest.skip("short names are switched off on this volume")
    assert os.path.samefile(short, spaced)
    _program(short, "fake-agent", "fake-agent 1.4.2")
    found = find(Kind(id="fake", display="Fake", detect=Detect(names=("fake-agent",))), search=[str(short)])
    assert found.version == "fake-agent 1.4.2"


def _startable_in(directory: Path) -> None:
    """Skip a test that has cmd.exe start a program in ``directory``, where it cannot.

    A ``.cmd`` that npm did not write is started through cmd.exe, which takes
    no path with spaces (``command_for``, as it is to be); a user's temporary
    directory may have them, and no short name to go by (they can be switched off).
    """
    if os.name == "nt" and " " in str(directory):
        pytest.skip("the temporary directory has spaces and no short name: cmd.exe cannot start a program there")


def _program(directory: Path, name: str, says: str) -> None:
    """A program that says its version, for the platform the tests run on.

    A test that starts one where it cannot be started is skipped (``_startable_in``).
    """
    _startable_in(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        (directory / f"{name}.cmd").write_text(f"@echo {says}\r\n", encoding="ascii")
    else:
        path = directory / name
        path.write_text(f"#!/bin/sh\necho '{says}'\n", encoding="ascii")
        path.chmod(0o755)


def test_a_kind_is_found_where_it_is_installed_with_its_version(tmp_path: Path) -> None:
    _program(tmp_path / "bin", "fake-agent", "fake-agent 1.4.2")
    kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-agent",)), min_version="1.4.0")
    found = find(kind, search=[str(tmp_path / "bin")])
    assert found.version == "fake-agent 1.4.2" and Path(found.path).stem == "fake-agent"
    with pytest.raises(AcpUnavailable, match="too old"):
        find(Kind(id="fake", display="Fake", detect=Detect(names=("fake-agent",)), min_version="2.0"), search=[str(tmp_path / "bin")])
    with pytest.raises(AcpUnavailable, match="not installed"):
        find(Kind(id="fake", display="Fake", detect=Detect(names=("nowhere-agent",))), search=[str(tmp_path / "bin")])


@pytest.mark.parametrize(("written", "version"), [
    (["fake-agent 1.4.2"], "fake-agent 1.4.2"),
    # Behind a word of something else.
    (["reading settings ...", "fake-agent 1.4.2"], "fake-agent 1.4.2"),
    # Word of a newer one is not its own version.
    (["fake-agent 2.6.7 is out", "1.19.6"], "1.19.6"),
    (["1.19.6", "fake-agent 2.6.7 is out"], "1.19.6"),
    (["no number here"], ""),
])
def test_a_version_is_found_in_whatever_a_program_writes_with_it(written: list[str], version: str) -> None:
    command = [sys.executable, "-c", f"print({chr(10).join(written)!r})"]
    assert catalog.ask_version(command, ("--version",)) == version


def test_a_kind_that_does_not_say_its_version_is_not_used_where_one_is_needed(tmp_path: Path, monkeypatch) -> None:
    """An older one may ask about nothing: one that answers too late, or not at all, is not taken for new enough."""
    _program(tmp_path / "bin", "fake-agent", "fake-agent 1.4.2")
    kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-agent",)), min_version="1.4.0")
    monkeypatch.setattr(catalog, "ask_version", lambda *args, **kwargs: "")
    with pytest.raises(AcpUnavailable, match="did not say its version"):
        find(kind, search=[str(tmp_path / "bin")])
    # Where none is needed, it is used all the same.
    assert find(replace(kind, min_version=""), search=[str(tmp_path / "bin")]).version == ""
    # Nor is one that drives a program which does not say.
    required = Requires(detect=Detect(names=("fake-cli",)), min_version="9.0.0", variable="FAKE_CLI")
    _program(tmp_path / "bin", "fake-cli", "9.0.1 (Fake CLI)")
    with pytest.raises(AcpUnavailable, match="did not say its version"):
        find(replace(kind, min_version="", requires=required), search=[str(tmp_path / "bin")])


@pytest.mark.parametrize(("says", "why"), [("v18.20.0", "the Node it runs on is v18.20.0"), ("", "did not say its version")])
def test_a_kind_is_not_used_on_a_node_that_is_too_old_or_does_not_say(tmp_path: Path, monkeypatch, says: str, why: str) -> None:
    _program(tmp_path / "bin", "fake-agent", "fake-agent 1.4.2")
    monkeypatch.setattr(catalog, "command_for", lambda path, environment=None: ("node", path))
    monkeypatch.setattr(catalog, "ask_version", lambda command, *args, **kwargs: says if len(command) == 1 else "fake-agent 1.4.2")
    kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-agent",)), needs_node="22.0.0")
    with pytest.raises(AcpUnavailable, match=why):
        find(kind, search=[str(tmp_path / "bin")])
    assert find(replace(kind, needs_node=""), search=[str(tmp_path / "bin")]).version == "fake-agent 1.4.2"


@pytest.mark.parametrize(("change", "node", "problem"), [
    ({}, "v22.1.0", None),
    ({"detect": Detect(names=("nowhere-agent",))}, "", ("runtime_not_installed", "nowhere-agent", None, "1.4.0")),
    ({"min_version": "2.0.0"}, "", ("runtime_too_old", "fake-agent", "1.4.2", "2.0.0")),
    ({"needs_node": "22.0.0"}, "v18.20.0", ("runtime_node_too_old", "node", "18.20.0", "22.0.0")),
    ({"needs_node": "22.0.0"}, "", ("runtime_node_too_old", "node", None, "22.0.0")),
    # One it drives: named itself, as it is what the user has to see to.
    ({"requires": Requires(detect=Detect(names=("nowhere-cli",)), min_version="9.0.0", variable="FAKE_CLI")}, "",
     ("runtime_not_installed", "nowhere-cli", None, "9.0.0")),
])
def test_what_is_the_matter_with_a_program_is_told_by_a_code(tmp_path: Path, monkeypatch, change, node: str, problem) -> None:
    """A page has words of its own for it, in the user's language; the sentence in English is kept beside it."""
    _program(tmp_path / "bin", "fake-agent", "fake-agent 1.4.2")
    monkeypatch.setattr(catalog, "command_for", lambda path, environment=None: ("node", path))
    monkeypatch.setattr(catalog, "ask_version", lambda command, *args, **kwargs: node if len(command) == 1 else "fake-agent 1.4.2")
    kind = replace(Kind(id="fake", display="Fake", detect=Detect(names=("fake-agent",)), min_version="1.4.0"), **change)
    driver = AcpKindDriver(kind, search=[str(tmp_path / "bin")])
    told = driver.fitness()
    assert told["min_version"] == kind.min_version
    if problem is None:
        assert told["problem"] is None and told["version"] == "fake-agent 1.4.2" and driver.installed()
        return
    assert told["version"] is None and not driver.installed() and str(driver.unfit())
    assert tuple(told["problem"][name] for name in ("code", "program", "have", "need")) == problem


def test_a_program_is_asked_its_version_with_nobodys_secrets(tmp_path: Path, monkeypatch) -> None:
    """It is asked as the list of runtimes is looked at: the user chose it for nothing yet."""
    _program(tmp_path / "bin", "fake-adapter", "adapter 0.1.0")
    _program(tmp_path / "bin", "fake-cli", "9.0.1 (Fake CLI)")
    given: list[dict[str, str]] = []
    ask = catalog.ask_version

    def asked(command: Any, args: Any, environment: Any = None) -> str:
        given.append(dict(environment))
        return ask(command, args, environment)

    monkeypatch.setattr(catalog, "ask_version", asked)
    kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-adapter",)),
                requires=Requires(detect=Detect(names=("fake-cli",)), min_version="9.0.0"))
    secrets = {"OPENAI_API_KEY": "a", "Anthropic_Auth_Token": "b", "GITHUB_TOKEN": "c", "AWS_SECRET_ACCESS_KEY": "d",
               "NEKO_INSTANCE_ACCESS_KEY": "e", "SHOP_PASSWORD": "f", "GITHUB_PAT": "g", "DB_PASS": "h", "MYSQL_PWD": "i",
               "SSH_PASSPHRASE": "j", "DATABASE_URL": "k", "SENTRY_DSN": "l",
               # Not by its name: an address with a password in it, whatever it is called.
               "MONGO_URI": "mongodb+srv://shop:m@db.example/shop", "APP_QUEUE": "amqp://:n@queue.example",
               "APP_LEDGER": "postgresql://me@corp.example:o@db.example/x"}
    # What a version manager of Node finds its programs by stays: without it none would be started.
    kept = {"VOLTA_HOME": "v", "FNM_MULTISHELL_PATH": "f", "NVM_HOME": "n", "KEYBOARD_LAYOUT": "de", "PWD": "w", "OLDPWD": "o",
            "NVM_NODEJS_ORG_MIRROR": "https://mirror.example:8443/node/@latest", "HTTPS_PROXY": "http://me:p@proxy.example:8080"}
    find(kind, search=[str(tmp_path / "bin")], environment={**os.environ, **secrets, **kept})
    assert len(given) == 2
    for environment in given:
        assert not set(secrets) & set(environment) and kept.items() <= environment.items()


def test_a_long_value_is_looked_through_for_a_password_once() -> None:
    """Looked through again from each of its letters, this one takes many seconds."""
    from config.native_runtime import env_without_secrets

    long = "a" * 150_000
    begun = time.perf_counter()
    assert env_without_secrets({"APP_CONFIG": long, "APP_QUEUE": f"{long}://shop:p@queue.example"}) == {"APP_CONFIG": long}
    assert time.perf_counter() - begun < 2


def test_a_program_it_drives_is_required_and_handed_to_it(tmp_path: Path) -> None:
    _program(tmp_path / "bin", "fake-adapter", "adapter 0.1.0")
    _program(tmp_path / "bin", "fake-cli", "9.0.1 (Fake CLI)")
    required = Requires(detect=Detect(names=("fake-cli",)), min_version="9.0.0", variable="FAKE_CLI")
    kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-adapter",)), requires=required)
    found = find(kind, search=[str(tmp_path / "bin")])
    assert Path(found.env["FAKE_CLI"]).stem == "fake-cli"
    old = Kind(id="fake", display="Fake", detect=Detect(names=("fake-adapter",)),
               requires=Requires(detect=Detect(names=("fake-cli",)), min_version="10.0"))
    with pytest.raises(AcpUnavailable, match="too old"):
        find(old, search=[str(tmp_path / "bin")])


@pytest.mark.skipif(os.name != "nt", reason="npm writes .cmd files on Windows only")
def test_a_cmd_npm_wrote_is_started_as_the_script_it_runs_with_node(tmp_path: Path) -> None:
    script = tmp_path / "node_modules" / "@fake" / "cli" / "bin" / "fake.js"
    script.parent.mkdir(parents=True)
    script.write_text("", encoding="ascii")
    (tmp_path / "node.exe").write_bytes(b"")
    shim = tmp_path / "fake.cmd"
    shim.write_text(
        '@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\nCALL :find_dp0\r\n'
        'IF EXIST "%dp0%\\node.exe" (\r\n  SET "_prog=%dp0%\\node.exe"\r\n) ELSE (\r\n  SET "_prog=node"\r\n)\r\n'
        'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\@fake\\cli\\bin\\fake.js" %*\r\n',
        encoding="ascii",
    )
    assert command_for(str(shim)) == (str(tmp_path / "node.exe"), str(script))
    # One it cannot read is started through cmd.exe, which takes no path with spaces as passed here.
    spaced = tmp_path / "with space"
    spaced.mkdir()
    (spaced / "plain.cmd").write_text("@echo hi\r\n", encoding="ascii")
    with pytest.raises(AcpUnavailable, match="cmd.exe"):
        command_for(str(spaced / "plain.cmd"))


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe is Windows'")
def test_a_cmd_npm_did_not_write_is_started_through_cmd_exe(tmp_path: Path) -> None:
    _startable_in(tmp_path)
    other = tmp_path / "plain.cmd"
    other.write_text("@echo hi\r\n", encoding="ascii")
    assert command_for(str(other))[-1] == str(other) and command_for(str(other))[1:4] == ("/d", "/s", "/c")


def test_a_registered_kind_is_installed_where_it_is_found_and_by_itself_installs_nothing(tmp_path: Path) -> None:
    _program(tmp_path / "bin", "fake-agent", "fake-agent 1.0.0")
    kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-agent",)), args=("acp",), install_help="https://example.com")
    driver = AcpKindDriver(kind, search=[str(tmp_path / "bin")])
    assert driver.installed() and driver.capabilities.model_route == "own"
    launch = driver.launch()
    assert launch.argv[-1] == "acp" and launch.version == "fake-agent 1.0.0"
    status = asyncio.run(driver.status())
    assert status["installed"] is True and status["verified"] == []
    assert status["install"]["can"] is False and status["managed"] is False
    with pytest.raises(AcpUnavailable):
        asyncio.run(driver.install(lambda *args, **kwargs: None))
    with pytest.raises(AcpUnavailable):
        asyncio.run(driver.uninstall(lambda *args, **kwargs: None))
    assert driver.is_unavailable(AcpUnavailable("x")) and driver.unsupported_reason(object()) is None
    missing = AcpKindDriver(Kind(id="gone", display="Gone", detect=Detect(names=("nowhere-agent",))), search=[str(tmp_path)])
    assert not missing.installed()
    assert "not installed" in asyncio.run(missing.status())["reason"]


def test_what_was_found_is_kept_a_while_and_looked_for_again_when_asked(tmp_path: Path, monkeypatch) -> None:
    calls = []
    real = catalog.find

    def counting(kind, **kwargs):
        calls.append(kind.id)
        return real(kind, **kwargs)

    monkeypatch.setattr(catalog, "find", counting)
    finder = catalog.Finder(Kind(id="gone", display="Gone", detect=Detect(names=("nowhere-agent",))), search=[str(tmp_path)])
    finder.look()
    finder.look()
    assert calls == ["gone"]
    finder.look(again=True)
    assert calls == ["gone", "gone"]


def test_a_look_that_began_before_it_was_forgotten_is_not_kept() -> None:
    there: list[Found] = []

    def managed() -> Found | None:
        if there:
            return there[0]
        # It comes while the user's own program is still being asked.
        there.append(Found(command=("ours",), path="ours", managed=True))
        finder.forget()
        return None

    finder = catalog.Finder(Kind(id="gone", display="Gone", detect=Detect(names=("nowhere-agent",))), search=[], managed=managed)
    assert finder.look()[0] is None and finder.look()[0] is there[0]


def test_the_bridge_needs_its_address_and_token(tmp_path: Path) -> None:
    import subprocess

    from nekopower.acp import bridge

    command = bridge.bridge_command()
    assert command is not None and command[0] == sys.executable
    env = {key: value for key, value in os.environ.items() if not key.startswith("NEKO_ACP_BRIDGE")}
    done = subprocess.run([*command], input=b"", capture_output=True, env=env, timeout=30, check=False)
    assert done.returncode == 2 and b"NEKO_ACP_BRIDGE_URL" in done.stderr


def test_the_bridge_handles_only_so_many_messages_at_once(monkeypatch) -> None:
    import io
    import threading
    import time

    from nekopower.acp import bridge

    monkeypatch.setattr(bridge, "_AT_ONCE", 2)
    running, most, lock = [0], [0], threading.Lock()

    def slow_post(url: str, token: str, body: bytes) -> tuple[int, bytes]:
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.2)
        with lock:
            running[0] -= 1
        return 202, b""

    monkeypatch.setattr(bridge, "_post", slow_post)
    lines = [b'{"jsonrpc": "2.0", "method": "notifications/x"}\n'] * 6
    bridge.Bridge("http://127.0.0.1:1/tools/mcp", "t", io.BytesIO()).relay_lines(iter(lines))
    assert most[0] == 2 and running[0] == 0


async def test_the_kinds_are_listed_by_the_names_a_page_shows(tmp_path: Path) -> None:
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    host = make_host(tmp_path, decision_llm=FakeDecisionLLM(), plugins_enabled=lambda: False)
    try:
        listed = (await host.runtimes())["runtimes"]
        assert [(item["name"], item.get("display")) for item in listed] == [
            ("builtin", None), (RUNTIME_DSH, "DeepSeek Harness"), *((kind.id, kind.display) for kind in CATALOG),
        ]
        assert listed[2]["capabilities"]["usage"] == "context" and listed[2]["capabilities"]["gateway"] is False
        assert (await host.set_default_runtime("codex"))["default"] == "codex"
    finally:
        await host.shutdown()


def test_an_empty_list_of_places_is_no_place_known_and_asked_about_as_outside(tmp_path: Path) -> None:
    from nekopower.acp.permissions import CallFacts, requests_of

    facts = CallFacts()
    facts.merge({"kind": "edit", "locations": [{"path": "a.txt"}]})
    facts.merge({"locations": []})
    (request,) = requests_of(facts, str(tmp_path))
    assert (request["category"], request["default"]) == ("outside_write", "ask")
    # Not given at all, what was said stands.
    facts.merge({"kind": "edit", "locations": [{"path": "a.txt"}]})
    facts.merge({"title": "still editing"})
    assert requests_of(facts, str(tmp_path))[0]["category"] == "workdir_files"


@pytest.mark.parametrize("kind", ["fetch", "other", ""])
def test_a_fetch_or_a_call_of_no_known_kind_is_asked_about_each_time(tmp_path: Path, kind: str) -> None:
    from nekopower.acp.permissions import CallFacts, requests_of

    facts = CallFacts()
    facts.merge({"kind": kind, "title": "x"} if kind else {"title": "x"})
    (request,) = requests_of(facts, str(tmp_path))
    # Whatever the settings allow for "other" without asking: a reason of its own makes the host ask.
    assert request["category"] == "other" and request["high_risk_reason"]


def test_a_file_is_told_as_deleted_by_the_kind_of_the_call_only() -> None:
    from nekopower.acp.updates import files_of

    emptied = {"content": [{"type": "diff", "path": "a.txt", "oldText": "one\n", "newText": ""}]}
    assert files_of(emptied, "edit")[0]["status"] == "modified"
    assert files_of(emptied, "delete")[0]["status"] == "deleted"
    added = {"content": [{"type": "diff", "path": "b.txt", "oldText": None, "newText": "x\n"}]}
    assert files_of(added, "edit")[0]["status"] == "added"


def test_lines_of_the_text_that_look_like_a_diffs_head_are_counted() -> None:
    from nekopower.acp.updates import files_of

    (changed,) = files_of({"content": [{"type": "diff", "path": "a.txt", "oldText": "--gone\nkeep\n", "newText": "keep\n++new\n"}]})
    assert (changed["added"], changed["deleted"]) == (1, 1)


def test_a_change_too_large_to_compare_is_told_without_its_lines() -> None:
    from nekopower.acp.updates import files_of

    big = "".join(f"line {index % 100}\n" for index in range(5_000))
    (changed,) = files_of({"content": [{"type": "diff", "path": "a.txt", "oldText": big, "newText": big[7:]}]})
    assert changed["status"] == "modified" and changed["patch"] is None and changed["added"] is None


def test_forgetting_a_session_removes_the_hosts_note_of_it(tmp_path: Path) -> None:
    driver = AcpKindDriver(KINDS["codex"], search=[str(tmp_path)])
    assert driver.forget_session(tmp_path) is False
    (tmp_path / "acp-session.json").write_text("{}", encoding="utf-8")
    assert driver.forget_session(tmp_path) is True and not (tmp_path / "acp-session.json").exists()
    # There, and it cannot be removed: said so, not taken for nothing there.
    (tmp_path / "acp-session.json").mkdir()
    with pytest.raises(OSError):
        driver.forget_session(tmp_path)


async def test_an_agent_is_given_the_hosts_environment_without_its_internal_secrets(tmp_path: Path) -> None:
    from nekopower.acp.driver import AcpLaunch, AcpRuntime

    runtime = AcpRuntime(
        lambda event: None, None, name="Fake", launch=lambda: AcpLaunch(argv=("x",), env={"MINE": "1"}),
        environment={"PATH": os.environ.get("PATH", ""), "NEKO_INSTANCE_ACCESS_KEY": "secret", "HOME_THING": "kept"},
    )
    try:
        plan = await runtime._plan_launch("shared")
        assert "NEKO_INSTANCE_ACCESS_KEY" not in plan.env and plan.env["HOME_THING"] == "kept" and plan.env["MINE"] == "1"
    finally:
        await runtime.shutdown()


async def test_a_commission_stopped_in_a_runtime_that_counts_no_tokens_is_told_so(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from config.prompts import prompts_nekopower_brain as brain
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    host = make_host(tmp_path, decision_llm=FakeDecisionLLM(), plugins_enabled=lambda: False)
    try:
        commission = SimpleNamespace(id="c1", session_id=None, runtime="opencode", lang="en", tokens=107)
        text, shown, notice = await host.task_agents._usage_stopped_notice(commission)
        assert text == brain.WORK_LIMIT_STOPPED_TEXT["en"] and notice["parts"][0]["key"] == "agent.hudNotice.workLimitStopped"

        # In the same one with the model the user set up with the host, whose tokens are counted: of those.
        async def works_with(_commission: object) -> str:
            return "host"

        monkeypatch.setattr(host.task_agents, "_account_of", works_with)
        text, shown, notice = await host.task_agents._usage_stopped_notice(commission)
        assert notice["parts"][0]["key"] == "agent.hudNotice.usageLimitStopped" and "107" in text
    finally:
        await host.shutdown()


def test_a_change_of_too_many_characters_is_not_split_into_lines(monkeypatch) -> None:
    from nekopower.acp import updates

    monkeypatch.setattr(updates, "_DIFF_MAX_CHARS", 10)
    split: list[str] = []

    class Watched(str):
        def splitlines(self, keepends: bool = False) -> list[str]:  # type: ignore[override]
            split.append(str(self))
            return super().splitlines(keepends)

    (changed,) = updates.files_of({"content": [{"type": "diff", "path": "a.txt", "oldText": Watched("a\n" * 20), "newText": Watched("b\n")}]})
    assert changed["patch"] is None and split == []


def test_the_bound_on_comparing_holds_for_all_the_files_of_a_call(monkeypatch) -> None:
    from nekopower.acp import updates

    monkeypatch.setattr(updates, "_DIFF_MAX_LINES", 10)
    block = {"type": "diff", "oldText": "a\nb\nc\n", "newText": "a\nb\n"}
    files = updates.files_of({"content": [{**block, "path": f"f{index}.txt"} for index in range(4)]})
    # Five lines each: the first two are compared, the rest are told without their lines.
    assert [item["patch"] is not None for item in files] == [True, True, False, False]


def test_the_command_line_inside_of_a_desktop_app_is_found_where_there_is_no_other(tmp_path: Path, monkeypatch) -> None:
    app = tmp_path / "App" / "App.exe"
    script = tmp_path / "App" / "resources" / "cli.cjs"
    kind = replace(
        KINDS["zcode"], min_version="0.16.0",
        detect=Detect(names=("no-such-program",), apps=((str(app), "resources/cli.cjs"),)),
    )
    asked: list[tuple[tuple[str, ...], str]] = []

    def says(command, _args, environment=None):
        asked.append((tuple(command), (environment or {}).get("ELECTRON_RUN_AS_NODE", "")))
        return "0.16.2"

    monkeypatch.setattr(catalog, "ask_version", says)
    app.parent.mkdir()
    app.write_bytes(b"")
    # The app without its command line in it is of no use.
    with pytest.raises(AcpUnavailable):
        find(kind)
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")
    found = find(kind)
    assert (found.command, found.env, found.version) == ((str(app), str(script)), {"ELECTRON_RUN_AS_NODE": "1"}, "0.16.2")
    # Without that variable the app itself would open, a window and all.
    assert asked == [((str(app), str(script)), "1")]
    # An installation of one's own is only what is in it.
    with pytest.raises(AcpUnavailable):
        find(kind, search=[str(tmp_path)])


@pytest.mark.parametrize("kind", ["qoder", "qoder-cn"])
def test_one_that_is_only_where_its_installer_puts_it_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    detect = next(each for each in CATALOG if each.id == kind).detect
    folder = tmp_path / (".qoder" if kind == "qoder" else ".qoder-cn") / "bin"
    folder.mkdir(parents=True)
    program = folder / (detect.names[0] + (".exe" if os.name == "nt" else ""))
    program.write_bytes(b"")
    program.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    found = catalog._which(detect, None, {"PATH": str(tmp_path)})
    assert found is not None and Path(found).parent == folder
