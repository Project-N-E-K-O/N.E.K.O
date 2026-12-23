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
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

# The sign-in the user already had on this computer, which the host never changes.
OWN = "own"

LOGIN_OWN = "own"
LOGIN_SUBSCRIPTION = "subscription"
LOGIN_KEY = "key"

Subscription = Literal["many", "own_only", "none"]
QuotaReport = Literal["none", "before_session", "after_session"]
KEY_FIELD_NAMES = ("key", "base_url", "model", "region")
_KEY_FIELD_MAX_LENGTH = 4096


class AccountRefused(ValueError):
    """What was asked of an account cannot be done; ``code`` says why, for the page to word it."""

    def __init__(self, code: str, **more: Any) -> None:
        self.code = code
        self.more = more
        super().__init__(code)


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


@dataclass(frozen=True, slots=True)
class AccountWays:
    """How one kind is given accounts."""

    # The variables that point it at an account's directory, each with the directory below it ("" is that one itself).
    home: Mapping[str, str]
    # Whether several of its sign-ins can stand beside each other on one computer.
    subscription: Subscription = "many"
    # What goes after what starts its program (``Found.command``), to sign in.
    sign_in: tuple[str, ...] = ()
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
    ),
    "opencode": AccountWays(
        # Its sign-in is in the first; its settings are under XDG_CONFIG_HOME and stay the user's.
        home={"XDG_DATA_HOME": "data", "XDG_STATE_HOME": "state"},
        # Without ``--standalone`` this command leaves a service running in the background.
        sign_in=("auth", "login", "--standalone"),
        # Names a database elsewhere.
        overrides=("OPENCODE_DB",),
    ),
}


def ways_of(kind_id: str) -> AccountWays | None:
    """Return how a kind is given accounts, or None where that is not known (it runs on the user's own sign-in only)."""
    return _WAYS.get(kind_id)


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
