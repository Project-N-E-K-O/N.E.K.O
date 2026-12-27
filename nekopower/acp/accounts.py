# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""How each kind of the catalog is given an account of its own: a directory, variables, a sign-in command.

Design document ``07``. An account the user registers is a directory below
the host's (``account_book.py``); a kind's program is pointed at
it by the variable it knows, and keeps its sign-in there itself. The host
runs none of the sign-ins, and reads, keeps, refreshes and passes on none of
what they leave behind. What is here is data of each kind:

* the variables that point it at a directory (``home``). OpenCode has two,
  and its settings stay the user's own, under a third;
* the variables that would go before the sign-in in that directory
  (``overrides``): a key the user has set for all programs, an address of
  another provider, what says "you run inside a session of mine". They are
  taken out for a registered account only. The sign-in the user already had
  on this computer (``OWN``) is started as it always was, with what the
  user's environment says;
* what its own program is run with to sign in (``sign_in``), in a terminal
  window the user sees;
* what a key is handed over in (``key_fields``), where it takes one.

An account with a key has a directory too: what a program writes down of its
work, and of the key it is given, would otherwise go into the user's own.

Beside these a kind may use the model the user set up with the host
(``HOST``, ``host_model``): it is pointed at the host's forwarder on the
loopback (``nekopower/dsh/endpoint.py``) with a token that is good for that
and for as long as its process lives, and never sees the key. It has a
directory of its own as well, so that no sign-in of the user's is used, or
changed.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from nekopower.runtime_drivers import HOST_ACCOUNT as HOST
from nekopower.runtime_drivers import AccountRefused as AccountRefused

# The sign-in the user already had on this computer, which the host never changes.
OWN = "own"

LOGIN_OWN = "own"
LOGIN_HOST = "host"
LOGIN_SUBSCRIPTION = "subscription"
LOGIN_KEY = "key"

Subscription = Literal["many", "own_only", "none"]
QuotaReport = Literal["none", "before_session", "after_session"]
KEY_FIELD_NAMES = ("key", "base_url", "model", "region")
_KEY_FIELD_MAX_LENGTH = 4096


@dataclass(frozen=True, slots=True)
class KeyField:
    """One thing to fill in for an account with a key, and the variable the program reads it from."""

    name: Literal["key", "base_url", "model", "region"]
    variable: str
    required: bool = True
    # What may be chosen, and what each is in the variable (empty: the variable is left out). None: any text.
    choices: Mapping[str, str] | None = None
    # The variable it goes into instead where another provider's address (``base_url``) is given with it.
    variable_elsewhere: str = ""

    def to_json(self) -> dict[str, Any]:
        shown: dict[str, Any] = {"name": self.name, "required": self.required}
        if self.choices is not None:
            shown["choices"] = list(self.choices)
        return shown


# What a model is asked in: Chat Completions, or Anthropic's Messages.
ModelInterface = Literal["chat", "messages"]
# Where a program finds what it shows the host's forwarder. Its settings name the variable, and never hold the token.
FORWARD_TOKEN = "NEKO_FORWARD_TOKEN"


@dataclass(frozen=True, slots=True)
class Forwarded:
    """The host's forwarder as one process is pointed at it, and the model behind it."""

    # The address below which each interface has its own path: ``/chat/completions``, ``/messages``.
    url: str
    token: str = field(repr=False)
    model: str
    interface: ModelInterface
    # How long a conversation the host manages its sessions for: neither program knows the model by its name.
    window: int
    # How much one answer may be, as the host's own runtime asks for it of this model.
    output: int
    # It is Anthropic's own service, which takes what is not published yet.
    anthropic: bool = False


@dataclass(frozen=True, slots=True)
class HostModelWay:
    """How one kind uses the model the user set up with the host."""

    # What it can ask a model in.
    interfaces: tuple[ModelInterface, ...]
    # The variables it is started with, and what goes into its settings (``Cautious.settings``).
    points: Callable[[Forwarded], tuple[Mapping[str, str], Mapping[str, Any]]]
    # Besides those of ``AccountWays``: what points it at a directory of this account, and what would go before it.
    home: Mapping[str, str] = field(default_factory=dict)
    overrides: tuple[str, ...] = ()
    # It knows how much each model at Anthropic's own service reads and writes, and is told nothing of it. So it is held
    # to no length of an answer there either: cut shorter than what it means to think alone, a request would be refused.
    knows_anthropic: bool = False


@dataclass(frozen=True, slots=True)
class AccountWays:
    """How one kind is given accounts."""

    # The variables that point it at an account's directory, each with the directory below it ("" is that one itself).
    home: Mapping[str, str]
    # Whether several of its sign-ins can stand beside each other on one computer.
    subscription: Subscription = "many"
    # What goes after what starts its program (``Found.command``), to sign in.
    sign_in: tuple[str, ...] = ()
    # What the user types into the program once it is open, where that command alone does not sign in.
    sign_in_then: str | None = None
    # Variables that go before the sign-in in the directory; taken out for a registered account.
    overrides: tuple[str, ...] = ()
    key_fields: tuple[KeyField, ...] = ()
    # What an account with a key is started with besides.
    key_variables: Mapping[str, str] = field(default_factory=dict)
    # Files a new directory begins with, by their name in it: one that is signed in to, and one with a key.
    seeds: Mapping[str, str] = field(default_factory=dict)
    key_seeds: Mapping[str, str] = field(default_factory=dict)
    # Whether it says how much of the account's quota is left, and from when on.
    quota: QuotaReport = "none"
    # How it uses the model the user set up with the host; None: it cannot.
    host_model: HostModelWay | None = None

    @property
    def takes_key(self) -> bool:
        return bool(self.key_fields)

    def to_json(self) -> dict[str, Any]:
        """What a page is told of it (``accounts`` of a runtime)."""
        return {
            "subscription": self.subscription,
            "key": self.takes_key,
            "key_fields": [item.to_json() for item in self.key_fields],
            "quota": self.quota,
        }


def _claude_code_forwarded(to: Forwarded) -> tuple[dict[str, str], dict[str, Any]]:
    """code.claude.com/docs/en/llm-gateway-protocol; it puts ``/v1/messages`` after the address itself."""
    models = ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL")
    return {
        "ANTHROPIC_BASE_URL": to.url.removesuffix("/v1"),
        "ANTHROPIC_AUTH_TOKEN": to.token,
        **dict.fromkeys(models, to.model),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        # Another service that speaks this interface may refuse a request with a field it does not know. Nor is its
        # model one this program knows the window of: it takes a million for granted, and sums up too late.
        **({} if to.anthropic else {
            "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1", "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(to.window),
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(to.output),
        }),
    }, {}


def _opencode_forwarded(to: Forwarded) -> tuple[dict[str, str], dict[str, Any]]:
    """opencode.ai/docs/providers, "Add a provider"."""
    speaks = {"chat": "openai-compatible", "messages": "anthropic"}[to.interface]
    return {FORWARD_TOKEN: to.token}, {
        # (Not by the model's own name, which may have a slash in it.)
        "model": "neko/main",
        "providers": {"neko": {
            "name": "N.E.K.O", "env": [FORWARD_TOKEN], "package": f"@opencode/ai/providers/{speaks}",
            "settings": {"baseURL": to.url}, "models": {"main": {"name": to.model, "limit": {"context": to.window, "output": to.output}}},
        }},
        # One request more for each session, for a title nobody is shown.
        "agents": {"title": {"disabled": True}},
        # No other, though the environment has a key for it: that stays there for the commands it runs (opencode.ai/docs/policies).
        "policies": [
            {"action": "provider.use", "resource": "*", "effect": "deny"},
            {"action": "provider.use", "resource": "neko", "effect": "allow"},
        ],
    }


# From the makers' documents and the adapters of the versions that were tried (``catalog.CATALOG``).
_WAYS: dict[str, AccountWays] = {
    "codex": AccountWays(
        home={"CODEX_HOME": ""},
        # Its adapter hands ``cli`` on to the Codex it brings along.
        sign_in=("cli", "login"),
        overrides=(
            "CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_ACCESS_TOKEN",
            "DEFAULT_AUTH_REQUEST", "MODEL_PROVIDER",
        ),
        key_fields=(KeyField("key", "CODEX_API_KEY"),),
        # Its adapter takes the key from there when it is told to, as the first session is opened.
        key_variables={"DEFAULT_AUTH_REQUEST": '{"methodId":"api-key"}'},
        # The sign-in stays in the directory and goes with it when the account is removed,
        # rather than in the system's credential store.
        seeds={"config.toml": 'cli_auth_credentials_store = "file"\n'},
        # A key is kept in memory only: on disk, the one it had first would go before one the user changed it to.
        key_seeds={"config.toml": 'cli_auth_credentials_store = "ephemeral"\n'},
        quota="before_session",
    ),
    "claude-code": AccountWays(
        home={"CLAUDE_CONFIG_DIR": ""},
        # Its adapter hands what follows ``--cli`` on to the user's Claude Code.
        sign_in=("--cli", "auth", "login"),
        overrides=(
            "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS",
            "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
            "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
            # The models of another provider, which go with its address.
            "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
            # That it runs inside a session of Claude Code.
            "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SSE_PORT",
        ),
        key_fields=(
            # Other providers say in their instructions for it to give theirs as a token.
            KeyField("key", "ANTHROPIC_API_KEY", variable_elsewhere="ANTHROPIC_AUTH_TOKEN"),
            KeyField("base_url", "ANTHROPIC_BASE_URL", required=False),
            KeyField("model", "ANTHROPIC_MODEL", required=False),
        ),
        quota="after_session",
        host_model=HostModelWay(interfaces=("messages",), points=_claude_code_forwarded, knows_anthropic=True),
    ),
    "opencode": AccountWays(
        # Its sign-in is in the first; its settings are under XDG_CONFIG_HOME and stay the user's.
        home={"XDG_DATA_HOME": "data", "XDG_STATE_HOME": "state"},
        # Without ``--standalone`` this command leaves a service running in the background.
        sign_in=("auth", "login", "--standalone"),
        # Names a database elsewhere.
        overrides=("OPENCODE_DB",),
        host_model=HostModelWay(
            interfaces=("chat", "messages"), points=_opencode_forwarded,
            # Its settings as well: the user's may name other providers, with keys in them. By its own variable, and not
            # XDG_CONFIG_HOME: the commands it runs have that too, and git and gh would not find the user's settings.
            home={"OPENCODE_CONFIG_DIR": "config"}, overrides=("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT"),
        ),
    ),
    "qwen-code": AccountWays(
        # docs/users/configuration/auth.md, packages/core/src/config/storage.ts: settings and sign-in follow it.
        home={"QWEN_HOME": ""},
        # Its command for signing in is gone (auth.md): it is opened, and asks by itself the first time.
        sign_in=(),
        sign_in_then="/auth",
        # modelConfigUtils.ts, ``getAuthTypeFromEnv``: any of these sets says what it signs in with.
        overrides=(
            "QWEN_OAUTH", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_WIRE_API", "QWEN_MODEL",
            "QWEN_CODE_MODEL", "QWEN_DEFAULT_AUTH_TYPE", "GEMINI_API_KEY", "GEMINI_MODEL", "GOOGLE_API_KEY", "GOOGLE_MODEL",
            "GOOGLE_CLOUD_PROJECT", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL",
            # Sessions elsewhere than in the directory of the account.
            "QWEN_RUNTIME_DIR",
            # That it runs inside a session of its own, or without the user's settings.
            "QWEN_CODE_SESSION_ID", "QWEN_CODE_SAFE_MODE", "QWEN_CODE_SIMPLE",
        ),
        # All three are needed for it to take them for a sign-in (the same function).
        key_fields=(
            KeyField("key", "OPENAI_API_KEY"),
            KeyField("base_url", "OPENAI_BASE_URL"),
            KeyField("model", "OPENAI_MODEL"),
        ),
        # Whether it says how much is left: not found.
        quota="none",
    ),
    "kimi-code": AccountWays(
        # docs/en/configuration/data-locations.md: settings, sessions and sign-in follow it. KIMI_SHARE_DIR is
        # the retired Python one's.
        home={"KIMI_CODE_HOME": ""},
        # docs/en/reference/kimi-command.md: a code to enter in the browser.
        sign_in=("login",),
        # docs/en/configuration/env-vars.md: with KIMI_MODEL_NAME set they go before the settings; KIMI_API_KEY
        # and the like are not read from the environment.
        overrides=(
            "KIMI_MODEL_NAME", "KIMI_MODEL_API_KEY", "KIMI_MODEL_BASE_URL", "KIMI_MODEL_PROVIDER_TYPE",
            "KIMI_CODE_BASE_URL", "KIMI_CODE_OAUTH_HOST", "KIMI_OAUTH_HOST", "KIMI_CODE_CUSTOM_HEADERS",
        ),
        # That a key alone is enough over ACP was not seen: server.ts takes any model that is ready, and the
        # retired one insisted on a sign-in.
        key_fields=(
            KeyField("key", "KIMI_MODEL_API_KEY"),
            KeyField("model", "KIMI_MODEL_NAME"),
            KeyField("base_url", "KIMI_MODEL_BASE_URL", required=False),
        ),
        quota="none",
    ),
    "codebuddy": AccountWays(
        # Its settings and sessions follow it, the sign-in does not (docs/cli/iam: the system's credential store;
        # CC Switch: one file for the whole computer). For accounts with a key, then, and no other.
        home={"CODEBUDDY_CONFIG_DIR": ""},
        subscription="own_only",
        sign_in=(),
        sign_in_then="/login",
        # docs/cli/env-vars; the token goes before the key (docs/cli/iam).
        overrides=(
            "CODEBUDDY_API_KEY", "CODEBUDDY_AUTH_TOKEN", "CODEBUDDY_BASE_URL", "CODEBUDDY_INTERNET_ENVIRONMENT",
            "CODEBUDDY_CUSTOM_HEADERS", "CODEBUDDY_MODEL",
            # That it runs as a worker of another one (docs/cli/daemon).
            "CODEBUDDY_SESSION_KIND", "CODEBUDDY_SESSION_NAME", "CODEBUDDY_SESSION_LOG",
        ),
        # A key is of one of its services, and does not work at another (docs/cli/acp, docs/cli/iam). Whether it
        # goes before the sign-in of the computer over ACP is documented only for ``-p``.
        key_fields=(
            KeyField("key", "CODEBUDDY_API_KEY"),
            KeyField(
                "region", "CODEBUDDY_INTERNET_ENVIRONMENT", required=False,
                choices={"international": "", "china": "internal", "ioa": "ioa"},
            ),
        ),
        quota="none",
    ),
    "qoder": AccountWays(
        home={"QODER_CONFIG_DIR": ""},
        # Its sign-in is in that directory by what CC Switch does with it (``.auth/user``, in a form of its own);
        # that two of them stand beside each other nobody has seen. "many" once somebody has.
        subscription="own_only",
        sign_in=("login",),
        # docs/cli/authentication: the token goes before the sign-in, and both at once fail. README: the rest
        # stand for arguments of the same name.
        overrides=(
            "QODER_PERSONAL_ACCESS_TOKEN", "QODER_SERVICE_ACCOUNT_KEY", "QODER_CLI_HOME", "QODER_CONFIG_DIR_NAME",
            "QODER_MODEL", "QODER_SUBAGENT_MODEL", "QODER_PERMISSION_MODE", "QODER_MCP_CONFIG", "QODER_WORKING_DIR",
            "QODER_SESSION_ID", "QODER_SESSION_NAME", "QODER_APPEND_SYSTEM_PROMPT",
        ),
        # A token of a person's account: what it uses is that account's.
        key_fields=(KeyField("key", "QODER_PERSONAL_ACCESS_TOKEN"),),
        quota="none",
    ),
    "qoder-cn": AccountWays(
        # docs.qoder.cn/cli/settings-reference: the same variables with another beginning.
        home={"QODERCN_CONFIG_DIR": ""},
        subscription="own_only",
        sign_in=("login",),
        overrides=(
            "QODERCN_PERSONAL_ACCESS_TOKEN", "QODERCN_SERVICE_ACCOUNT_KEY", "QODERCN_CLI_HOME", "QODERCN_CONFIG_DIR_NAME",
            "QODERCN_MODEL", "QODERCN_SUBAGENT_MODEL", "QODERCN_PERMISSION_MODE", "QODERCN_WORKING_DIR",
            "QODERCN_SESSION_ID", "QODERCN_SESSION_NAME", "QODERCN_APPEND_SYSTEM_PROMPT",
        ),
        key_fields=(KeyField("key", "QODERCN_PERSONAL_ACCESS_TOKEN"),),
        quota="none",
    ),
    "zcode": AccountWays(
        # Its settings and its sign-in; its sessions are in one database for the whole computer, wherever this points.
        home={"ZCODE_DATA_BASE_DIR": ""},
        # An account that was signed in to does not work here (``zcode_bridge``): the user's own settings, with a key in them.
        subscription="own_only",
        quota="none",
    ),
    "antigravity": AccountWays(
        # Nothing points it at another directory (docs/install: one sign-in in the system's credential store, for
        # its app, its command line and its IDE). So the user's own sign-in, and no account besides.
        home={},
        subscription="own_only",
        # Since 1.5.28.
        sign_in=("login",),
        quota="none",
    ),
}


def ways_of(kind_id: str) -> AccountWays | None:
    """Return how a kind is given accounts, or None where that is not known (it runs on the user's own sign-in only)."""
    return _WAYS.get(kind_id)


def interface_of(provider_type: str | None, dialect: str | None, base_url: str | None) -> ModelInterface | None:
    """Return what a model the user set up is asked in; None where that is neither of the two.

    By the provider or protocol they chose. Only Google's goes by one name
    at both of its addresses: the one it speaks chat completions at, which
    the named provider has, ends in ``/openai``.
    """
    from config.providers import is_gemini_native_dialect
    from utils.llm_client import _is_anthropic_endpoint

    if _is_anthropic_endpoint(provider_type=provider_type, dialect=dialect):
        return "messages"
    if is_gemini_native_dialect(dialect) and not str(base_url or "").split("?")[0].rstrip("/").endswith("/openai"):
        return None
    return "chat"


def host_model_refusal(way: HostModelWay | None, model: Mapping[str, Any] | None, *, free: bool) -> str | None:
    """Return why a kind (``AccountWays.host_model``) cannot use a model the user set up with the host, as a code a page
    has words for; None where it can.

    ``model`` has ``model``, ``base_url``, ``provider_type`` and
    ``api_protocol``; None or empty where none is set up.
    """
    if way is None:
        return "host_model_unsupported"
    if not model or not model.get("model") or not model.get("base_url"):
        return "host_model_none"
    if str(model.get("provider_type") or "").strip().lower() == "chatgpt":
        # Its sign-in is the host's client's own, and is not handed on.
        return "host_model_chatgpt"
    if free:
        # The owner, 2026-12-26: not for now.
        return "host_model_free"
    interface = interface_of(model.get("provider_type"), model.get("api_protocol"), model.get("base_url"))
    if interface not in way.interfaces:
        # (One that speaks chat completions as well has another way out than a model of Anthropic's interface.)
        return "host_model_gemini" if interface is None and "chat" in way.interfaces else "host_model_interface"
    return None


def host_directory(root: Path, kind_id: str) -> Path:
    """Where a kind keeps what it writes down as it uses the host's model: the sessions of all of these are there."""
    return root / f"host-{kind_id}"


def host_variables(ways: AccountWays, directory: Path) -> dict[str, str]:
    """Return the variables that point a kind at its directory for the host's model."""
    assert ways.host_model is not None
    return {name: str(directory / below if below else directory) for name, below in {**ways.home, **ways.host_model.home}.items()}


def host_environment(ways: AccountWays, environment: Mapping[str, str], directory: Path) -> dict[str, str]:
    """Return the environment a program uses the host's model in, but for where that is (``HostModelWay.points``)."""
    assert ways.host_model is not None
    given = host_variables(ways, directory)
    return {**without(environment, (*ways.overrides, *ways.host_model.overrides, FORWARD_TOKEN, *given)), **given}


def without(environment: Mapping[str, str], names: tuple[str, ...]) -> dict[str, str]:
    """Return an environment without some variables; on Windows whatever the case they are written in."""
    if os.name == "nt":
        gone = {name.upper() for name in names}
        return {name: value for name, value in environment.items() if name.upper() not in gone}
    return {name: value for name, value in environment.items() if name not in names}


def variables_of(ways: AccountWays, directory: Path, key: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return the variables an account of a kind is started with: where its directory is, and its key where it has one."""
    given = {name: str(directory / below if below else directory) for name, below in ways.home.items()}
    if not key:
        return given
    given.update(ways.key_variables)
    for item in ways.key_fields:
        value = key.get(item.name, "")
        if item.choices is not None:
            value = item.choices.get(value, "")
        if value:
            given[item.variable_elsewhere if item.variable_elsewhere and key.get("base_url") else item.variable] = value
    return given


def environment_of(
    ways: AccountWays, environment: Mapping[str, str], directory: Path, key: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return the environment a program works in as a registered account: the one given, with nothing before that account."""
    return {**without(environment, (*ways.overrides, *ways.home)), **variables_of(ways, directory, key)}


def key_of(ways: AccountWays, given: Mapping[str, Any], *, had: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return what was filled in for an account with a key, checked; what is not given stays as it was (``had``).

    Raises ``AccountRefused``: ``account_key_unsupported``,
    ``account_key_missing``, ``account_bad_url`` or ``bad_text``, with the
    field where it is about one.
    """
    if not ways.takes_key:
        raise AccountRefused("account_key_unsupported")
    kept = dict(had or {})
    for item in ways.key_fields:
        value = given.get(item.name)
        if value is None:
            value = kept.get(item.name, "")
        if not isinstance(value, str) or len(value) > _KEY_FIELD_MAX_LENGTH:
            raise AccountRefused("bad_text", field=item.name)
        value = value.strip()
        # A variable of a process ends at a NUL, and a line break in a key is a slip of the clipboard.
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise AccountRefused("bad_text", field=item.name)
        if not value:
            if item.required:
                raise AccountRefused("account_key_missing", field=item.name)
            kept.pop(item.name, None)
            continue
        if item.choices is not None and value not in item.choices:
            raise AccountRefused("bad_text", field=item.name)
        if item.name == "base_url" and not _is_web_address(value):
            raise AccountRefused("account_bad_url", field=item.name)
        kept[item.name] = value
    return kept


def _is_web_address(value: str) -> bool:
    # ``http`` as well: many a service runs on the user's own computer or network.
    try:
        parts = urlsplit(value)
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False
