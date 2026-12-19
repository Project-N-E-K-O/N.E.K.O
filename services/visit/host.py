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

"""Host capabilities visit services borrow from higher/peer application layers.

``services`` sits below ``main_routers`` and never imports ``main_logic`` or
``main_routers`` (enforced by ``scripts/check_module_layering.py``). The small
set of sanitizer, ticket-identity, file-lock, character-lookup, and OAuth
session primitives owned by ``main_logic.visit`` and ``main_routers`` are
pushed down here when the router facades are imported.

Owners install late-binding callables that resolve their module attributes on
each call so existing test monkeypatches on ``main_routers.visit_router.*``
continue to take effect transparently. Only the standard library is imported
here so any owner can register without import cycles.
"""

from __future__ import annotations

import time as _stdlib_time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Generic, TypeVar


class CapabilityNotInstalled(RuntimeError):
    """A visit host capability was invoked before its owner module registered it."""


_Ports = TypeVar("_Ports")


class HostBinding(Generic[_Ports]):
    """Install one complete, typed set of capabilities at the application boundary.

    Ports have no default (an unwired operation must never touch real files or
    accounts). Their callbacks look up mutable settings and host functions on
    each use, so the same binding also works across account changes and resets.
    """

    def __init__(self, contract: type[_Ports]) -> None:
        self._contract = contract
        self._instance: _Ports | None = None

    def install(self, instance: _Ports) -> None:
        if not isinstance(instance, self._contract):
            raise TypeError(f"expected {self._contract.__name__}")
        self._instance = instance

    def __call__(self) -> _Ports:
        if self._instance is None:
            raise CapabilityNotInstalled(f"visit host {self._contract.__name__} is not installed")
        return self._instance


_fold_text: Callable[[str], str] | None = None
_strip_control_chars: Callable[[str], str] | None = None
_redact_outbound: Callable[..., str] | None = None
_find_peer_ngram: Callable[..., tuple[str, ...] | None] | None = None
_sanitize_display_name: Callable[..., str | None] | None = None

_peek_ticket_claims: Callable[[str], Any] | None = None
_malformed_ticket_error: type[BaseException] | None = None
_ticket_ttl_s: Callable[[str], int] | None = None
_parse_pubkeys_response: Callable[..., Any] | None = None
_pubkey_set_from_runtime: Callable[..., Any] | None = None

_path_lock: Callable[[Path], AbstractContextManager[Any]] | None = None
_resolve_char_uid: Callable[[str], Awaitable[str | None]] | None = None
_resolve_char_name: Callable[[str], Awaitable[str | None]] | None = None

_servers_session: Callable[[], Awaitable[Any]] | None = None
_credentials_time_getter: Callable[[], Any] | None = None


def _require_callable(value: Any, name: str) -> Any:
    if not callable(value):
        raise TypeError(f"visit host capability {name!r} must be callable")
    return value


def _require_installed(value: Any, name: str) -> Any:
    if value is None:
        raise CapabilityNotInstalled(f"visit host capability {name!r} is not installed")
    return value


def install_visit_sanitize(
    *,
    fold_text: Callable[[str], str] | None = None,
    strip_control_chars: Callable[[str], str] | None = None,
    redact_outbound: Callable[..., str] | None = None,
    find_peer_ngram: Callable[..., tuple[str, ...] | None] | None = None,
    sanitize_display_name: Callable[..., str | None] | None = None,
) -> None:
    """Register late-binding text sanitization primitives from ``main_logic.visit.sanitize``."""
    global _fold_text, _strip_control_chars, _redact_outbound, _find_peer_ngram, _sanitize_display_name
    if fold_text is not None:
        _fold_text = _require_callable(fold_text, "fold_text")
    if strip_control_chars is not None:
        _strip_control_chars = _require_callable(strip_control_chars, "strip_control_chars")
    if redact_outbound is not None:
        _redact_outbound = _require_callable(redact_outbound, "redact_outbound")
    if find_peer_ngram is not None:
        _find_peer_ngram = _require_callable(find_peer_ngram, "find_peer_ngram")
    if sanitize_display_name is not None:
        _sanitize_display_name = _require_callable(sanitize_display_name, "sanitize_display_name")


def install_visit_identity(
    *,
    peek_ticket_claims: Callable[[str], Any],
    malformed_ticket_error: type[BaseException],
    ticket_ttl_s: Callable[[str], int],
    parse_pubkeys_response: Callable[..., Any],
    pubkey_set_from_runtime: Callable[..., Any],
) -> None:
    """Register late-binding ticket/pubkey primitives from ``main_logic.visit.identity``."""
    global _peek_ticket_claims, _malformed_ticket_error, _ticket_ttl_s
    global _parse_pubkeys_response, _pubkey_set_from_runtime
    if not (isinstance(malformed_ticket_error, type) and issubclass(malformed_ticket_error, BaseException)):
        raise TypeError("visit host capability 'malformed_ticket_error' must be an exception class")
    _peek_ticket_claims = _require_callable(peek_ticket_claims, "peek_ticket_claims")
    _malformed_ticket_error = malformed_ticket_error
    _ticket_ttl_s = _require_callable(ticket_ttl_s, "ticket_ttl_s")
    _parse_pubkeys_response = _require_callable(parse_pubkeys_response, "parse_pubkeys_response")
    _pubkey_set_from_runtime = _require_callable(pubkey_set_from_runtime, "pubkey_set_from_runtime")


def install_visit_storage(
    *,
    path_lock: Callable[[Path], AbstractContextManager[Any]] | None = None,
    resolve_char_uid: Callable[[str], Awaitable[str | None]] | None = None,
    resolve_char_name: Callable[[str], Awaitable[str | None]] | None = None,
) -> None:
    """Register per-path locking and character UID resolution primitives."""
    global _path_lock, _resolve_char_uid, _resolve_char_name
    if path_lock is not None:
        _path_lock = _require_callable(path_lock, "path_lock")
    if resolve_char_uid is not None:
        _resolve_char_uid = _require_callable(resolve_char_uid, "resolve_char_uid")
    if resolve_char_name is not None:
        _resolve_char_name = _require_callable(resolve_char_name, "resolve_char_name")


def install_visit_servers_session(*, servers_session: Callable[[], Awaitable[Any]]) -> None:
    """Register the community OAuth session resolver owned by ``main_routers``."""
    global _servers_session
    _servers_session = _require_callable(servers_session, "servers_session")


def install_visit_credentials_time(*, time_module_getter: Callable[[], Any]) -> None:
    """Register a late-binding getter for the facade's ``time`` module."""
    global _credentials_time_getter
    _credentials_time_getter = _require_callable(time_module_getter, "time_module_getter")


# -- Accessors ---------------------------------------------------------------


def fold_text(text: str) -> str:
    return _require_installed(_fold_text, "fold_text")(text)


def strip_control_chars(text: str) -> str:
    return _require_installed(_strip_control_chars, "strip_control_chars")(text)


def redact_outbound(text: str, *, family_names: Iterable[str], replacement: str) -> str:
    return _require_installed(_redact_outbound, "redact_outbound")(
        text, family_names=family_names, replacement=replacement,
    )


def find_peer_ngram(text: str, sections: Iterable[str], n: int) -> tuple[str, ...] | None:
    return _require_installed(_find_peer_ngram, "find_peer_ngram")(text, sections, n)


def sanitize_display_name(raw_name: str | None, *, protected_names: Iterable[str]) -> str | None:
    return _require_installed(_sanitize_display_name, "sanitize_display_name")(
        raw_name, protected_names=protected_names,
    )


def peek_ticket_claims(ticket: str) -> Any:
    return _require_installed(_peek_ticket_claims, "peek_ticket_claims")(ticket)


def malformed_ticket_error() -> type[BaseException]:
    return _require_installed(_malformed_ticket_error, "malformed_ticket_error")


def ticket_ttl_s(role: str) -> int:
    return _require_installed(_ticket_ttl_s, "ticket_ttl_s")(role)


def parse_pubkeys_response(payload: Any, *, fetched_at: float) -> Any:
    return _require_installed(_parse_pubkeys_response, "parse_pubkeys_response")(
        payload, fetched_at=fetched_at,
    )


def pubkey_set_from_runtime(*, now: float, fetched: Any) -> Any:
    return _require_installed(_pubkey_set_from_runtime, "pubkey_set_from_runtime")(
        now=now, fetched=fetched,
    )


def path_lock(path: Path) -> AbstractContextManager[Any]:
    return _require_installed(_path_lock, "path_lock")(path)


async def resolve_char_uid(name: str) -> str | None:
    return await _require_installed(_resolve_char_uid, "resolve_char_uid")(name)


async def resolve_char_name(character_uid: str) -> str | None:
    return await _require_installed(_resolve_char_name, "resolve_char_name")(character_uid)


async def servers_session() -> Any:
    return await _require_installed(_servers_session, "servers_session")()


def credentials_time() -> Any:
    """Return the late-bound credentials ``time`` module, defaulting to stdlib ``time``."""
    return _credentials_time_getter() if _credentials_time_getter is not None else _stdlib_time
