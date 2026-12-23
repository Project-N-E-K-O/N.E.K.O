# -*- coding: utf-8 -*-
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

"""Process-wide defaults for native math libraries.

These have to be in ``os.environ`` before the library's shared object loads, so
this module imports only the standard library and ``config/__init__.py``
applies it ahead of every other import.

OpenBLAS (bundled with numpy, and separately with scipy) sizes its thread pool
from the CPU count when its library loads, and reserves a 32 MiB work buffer
per thread up front. On a 20-thread machine ``import numpy`` alone commits
about 615 MiB and starts 19 threads in every process that imports it. The pages
are never touched, so they stay out of the working set and out of Task
Manager's default column, but they still count against the system commit limit
(RAM plus page file). The backend only does small matrix work with numpy --
audio buffers and 256-dimension embedding similarity -- and embedding inference
runs on onnxruntime's own pool, so one BLAS thread is enough.

That reasoning holds for the backend's own processes, plugin processes
included. It does not hold for a program run on the user's behalf, such as a
command the agent runs in the user's project, which may well be heavy numpy
work. So an injected default is marked, and ``env_for_user_programs`` hands
such programs an environment without it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Mapping, MutableMapping

OPENBLAS_THREADS_ENV = "OPENBLAS_NUM_THREADS"
DEFAULT_OPENBLAS_THREADS = "1"

# OpenBLAS takes its thread count from the first of these that holds a positive
# number, in this order (measured against the OpenBLAS 0.3.23 bundled with
# numpy 1.26: the default variable outranks the GotoBLAS and OpenMP ones).
THREAD_COUNT_ENVS = (
    OPENBLAS_THREADS_ENV,
    "OPENBLAS_DEFAULT_NUM_THREADS",
    "GOTO_NUM_THREADS",
    "OMP_NUM_THREADS",
)

# Set next to an injected default, holding the injected value. A thread count
# the user set carries no marker.
INJECTED_THREADS_MARKER_ENV = "NEKO_INJECTED_OPENBLAS_THREADS"

# Environment variables that user commands rely on to run tools, resolve paths,
# reach virtual environments, or route HTTP traffic. They are never scrubbed,
# even if a caller passes them in custom scrub lists.
PROTECTED_USER_ENV_NAMES: frozenset[str] = frozenset(
    {
        "PATH",
        "PATHEXT",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "TEMP",
        "TMP",
        "TMPDIR",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "VIRTUAL_ENV",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "SHELL",
        "USER",
        "USERNAME",
        "LOGNAME",
        "PWD",
        "SHLVL",
    }
)

# Prefixes of user toolchain variables that are never scrubbed.
PROTECTED_USER_ENV_PREFIXES: tuple[str, ...] = ("CONDA_",)

# Exact internal N.E.K.O. and host control secrets scrubbed before spawning
# user-facing or task-agent subprocesses. ``NEKO_INSTANCE_ID`` is included
# because ``config/network.py`` falls back ``AUTOSTART_CSRF_TOKEN`` to it when
# ``NEKO_AUTOSTART_CSRF_TOKEN`` is unset.
INTERNAL_SENSITIVE_ENV_NAMES: frozenset[str] = frozenset(
    {
        "NEKO_RUNTIME_SHUTDOWN_TOKEN",
        "NEKO_AUTOSTART_CSRF_TOKEN",
        "NEKO_INSTANCE_ID",
        "NEKO_INSTANCE_ACCESS_KEY",
        "NEKO_OWNER_START_TOKEN",
        "NEKO_RUN_TOKEN_SECRET",
        "NEKO_SURVEY_HMAC_SECRET",
        "NEKO_TELEMETRY_HMAC_SECRET",
        "NEKO_VISIT_DEV_LIVEKIT_API_KEY",
        "NEKO_VISIT_DEV_LIVEKIT_SECRET",
        "NEKO_VISIT_DEV_KEYFILE",
        "VISIT_DEV_LIVEKIT_API_KEY",
        "VISIT_DEV_LIVEKIT_SECRET",
        "VISIT_DEV_KEYFILE",
        # Legacy monitor tokens retained so stale entries in old .env files are
        # still scrubbed before spawning subprocesses.
        "MONITOR_TOKEN",
        "MONITOR_VIEWER_TOKEN",
        "NEKOPOWER_DSH_ENDPOINT_TOKEN",
        "ANTIGRAVITY_CSRF_TOKEN",
    }
)

# Internal N.E.K.O. and host prefixes whose variables are scrubbed when their
# remaining name carries a sensitive token below. Ordinary user developer
# variables (such as ``OPENAI_API_KEY`` or ``GITHUB_TOKEN``) do not start with
# these prefixes and are left untouched unless explicitly requested.
INTERNAL_SENSITIVE_ENV_PREFIXES: tuple[str, ...] = (
    "NEKO_",
    "NEKOPOWER_",
    "ANTIGRAVITY_",
)

# Underscore-delimited segments that mark an internal variable as sensitive.
# Matching by segment prevents false positives on words such as ``AUTHOR`` or
# ``KEYWORDS`` while still catching any internal auth/token/secret/key/password
# variable.
INTERNAL_SENSITIVE_ENV_TOKENS: tuple[str, ...] = (
    "TOKEN",
    "SECRET",
    "KEY",
    "KEYFILE",
    "APIKEY",
    "PASSWORD",
    "PASSWD",
    "AUTH",
    "CSRF",
    "CREDENTIAL",
    "CREDENTIALS",
    "COOKIE",
    "PRIVATE",
    "HMAC",
    "SIGNATURE",
)

# Unambiguous suffixes that also match compound segments without an underscore
# (e.g. ``NEKO_MYTOKEN`` or ``NEKO_DBPASSWD``) when present in the active
# ``sensitive_tokens`` set.
_COMPOUND_SENSITIVE_SUFFIXES: frozenset[str] = frozenset(
    {
        "TOKEN",
        "SECRET",
        "PASSWORD",
        "PASSWD",
        "KEYFILE",
        "APIKEY",
        "CSRF",
    }
)

_ASCII_DIGITS = "0123456789"
# What C ``isspace`` accepts in the "C" locale: space, tab, newline, vertical
# tab, form feed, carriage return. ``str.lstrip()`` alone would also drop
# Unicode spaces, which ``atoi`` does not skip.
_C_WHITESPACE = "".join(map(chr, (32, 9, 10, 11, 12, 13)))


def _sets_a_thread_count(value: str | None) -> bool:
    """Whether OpenBLAS would use ``value`` rather than fall back to the CPU count.

    OpenBLAS reads the value with C ``atoi``: leading whitespace, an optional
    sign, then digits; anything after the digits is ignored. Zero and negative
    results count as unset.

    A count too large for a C ``int`` is treated as set, and left alone. What
    OpenBLAS makes of one is not predictable from here: measured on Windows
    it is capped to the CPU count, while glibc's ``atoi`` wraps modulo 2**32,
    so the result there can be anything from one thread to every core.
    """
    if not value:
        return False
    text = value.lstrip(_C_WHITESPACE)
    if text[:1] == "-":
        return False
    if text[:1] == "+":
        text = text[1:]
    for char in text:
        if char not in _ASCII_DIGITS:
            return False
        if char != "0":
            return True
    return False


def apply_native_runtime_defaults(environ: MutableMapping[str, str] | None = None) -> None:
    """Fill in native-library defaults without overriding an explicit setting.

    A thread count the user set (shell, ``.env``, container) through any of
    ``THREAD_COUNT_ENVS`` wins. A value OpenBLAS would ignore -- blank, zero,
    negative, not a number -- is treated as unset, because OpenBLAS then sizes
    the pool from the CPU count. Everything this process starts inherits the
    result through the environment, along with the marker that says the
    default was injected rather than chosen by the user.
    """
    env = os.environ if environ is None else environ
    if any(_sets_a_thread_count(env.get(name)) for name in THREAD_COUNT_ENVS):
        return
    env[OPENBLAS_THREADS_ENV] = DEFAULT_OPENBLAS_THREADS
    env[INJECTED_THREADS_MARKER_ENV] = DEFAULT_OPENBLAS_THREADS


def _normalize_env_names(names: Collection[str]) -> frozenset[str]:
    return frozenset(item.strip().upper() for item in names if item and item.strip())


def _is_protected_env_name(
    upper_name: str,
    *,
    protected_names: frozenset[str],
    protected_prefixes: tuple[str, ...],
) -> bool:
    if upper_name in protected_names:
        return True
    return any(upper_name.startswith(prefix) for prefix in protected_prefixes)


def _is_sensitive_env_name(
    name: str,
    *,
    exact_names: frozenset[str],
    sensitive_prefixes: tuple[str, ...],
    sensitive_tokens: frozenset[str],
    compound_suffixes: tuple[str, ...],
    protected_names: frozenset[str],
    protected_prefixes: tuple[str, ...],
    extra_names: frozenset[str],
) -> bool:
    upper = name.upper()
    if _is_protected_env_name(
        upper,
        protected_names=protected_names,
        protected_prefixes=protected_prefixes,
    ):
        return False
    if upper in exact_names or upper in extra_names:
        return True
    for prefix in sensitive_prefixes:
        if not upper.startswith(prefix):
            continue
        remainder = upper[len(prefix) :]
        for segment in remainder.split("_"):
            if not segment:
                continue
            if segment in sensitive_tokens:
                return True
            if compound_suffixes and any(segment.endswith(suffix) for suffix in compound_suffixes):
                return True
    return False


def scrub_sensitive_env(
    environ: Mapping[str, str] | None = None,
    *,
    exact_names: Collection[str] = INTERNAL_SENSITIVE_ENV_NAMES,
    sensitive_prefixes: tuple[str, ...] = INTERNAL_SENSITIVE_ENV_PREFIXES,
    sensitive_tokens: Collection[str] = INTERNAL_SENSITIVE_ENV_TOKENS,
    protected_names: Collection[str] = PROTECTED_USER_ENV_NAMES,
    protected_prefixes: tuple[str, ...] = PROTECTED_USER_ENV_PREFIXES,
    extra_names: Collection[str] = (),
) -> dict[str, str]:
    """Return a copy of ``environ`` with internal N.E.K.O. and host secrets removed.

    Matching is case-insensitive so Windows mixed-case variables are handled
    consistently, while preserved keys keep their original casing. Variables in
    ``protected_names`` or matching ``protected_prefixes`` are always retained,
    even if also listed in ``exact_names`` or ``extra_names``. Ordinary user
    developer variables (such as ``OPENAI_API_KEY``) are kept unless explicitly
    passed in ``extra_names`` or ``exact_names``.
    """
    source = os.environ if environ is None else environ
    norm_exact = _normalize_env_names(exact_names)
    norm_extra = _normalize_env_names(extra_names)
    norm_protected = _normalize_env_names(protected_names)
    norm_protected_prefixes = tuple(p.strip().upper() for p in protected_prefixes if p and p.strip())
    norm_prefixes = tuple(p.strip().upper() for p in sensitive_prefixes if p and p.strip())
    norm_tokens = _normalize_env_names(sensitive_tokens)
    compound_suffixes = tuple(sorted(norm_tokens & _COMPOUND_SENSITIVE_SUFFIXES))
    return {
        key: value
        for key, value in source.items()
        if not _is_sensitive_env_name(
            key,
            exact_names=norm_exact,
            sensitive_prefixes=norm_prefixes,
            sensitive_tokens=norm_tokens,
            compound_suffixes=compound_suffixes,
            protected_names=norm_protected,
            protected_prefixes=norm_protected_prefixes,
            extra_names=norm_extra,
        )
    }


# What names a secret in a variable of any program's, besides the internal tokens
# (``GITHUB_PAT``, ``DB_PASS``, ``MYSQL_PWD``, ``SENTRY_DSN``). ``PWD`` alone is the shell's directory.
_ANY_SECRET_ENV_TOKENS: tuple[str, ...] = (*INTERNAL_SENSITIVE_ENV_TOKENS, "PAT", "PASS", "PWD", "PASSPHRASE", "DSN")
# Addresses that commonly have a password in them, also where it is not where an address has it.
_ANY_SECRET_ENV_NAMES: tuple[str, ...] = ("DATABASE_URL", "REDIS_URL", "MONGODB_URI", "MONGO_URL")
# An address with a password in it, whatever the variable is called. (Of its scheme the last
# letter alone: a long value would be looked through again from every letter of it.)
_ADDRESS_WITH_PASSWORD = re.compile(r"[A-Za-z0-9+.-]://[^\s/?#@:]*:[^\s/?#@]+@")


def env_without_secrets(environ: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of ``environ`` without any variable that says it holds a secret, whoever's it is.

    For a program that is only asked something about itself (its version, say)
    and needs none of them. By the same names as the internal secrets and
    some more, but in every variable: ``OPENAI_API_KEY`` and ``GITHUB_TOKEN``
    are left out here. So is one whose value is an address with a password
    in it. One that shows neither is kept. What a program needs to be started
    stays (its paths, the proxy, a version manager's own variables).
    """
    tokens = _normalize_env_names(_ANY_SECRET_ENV_TOKENS)
    exact_names = _normalize_env_names((*INTERNAL_SENSITIVE_ENV_NAMES, *_ANY_SECRET_ENV_NAMES))
    compound_suffixes = tuple(sorted(tokens & _COMPOUND_SENSITIVE_SUFFIXES))
    protected_names = _normalize_env_names((*PROTECTED_USER_ENV_NAMES, "PWD"))
    protected_prefixes = tuple(prefix.upper() for prefix in PROTECTED_USER_ENV_PREFIXES)

    def tells(name: str, value: str) -> bool:
        if _is_protected_env_name(name.upper(), protected_names=protected_names, protected_prefixes=protected_prefixes):
            return False
        return _is_sensitive_env_name(
            name,
            exact_names=exact_names,
            # Every name begins with it.
            sensitive_prefixes=("",),
            sensitive_tokens=tokens,
            compound_suffixes=compound_suffixes,
            protected_names=protected_names,
            protected_prefixes=protected_prefixes,
            extra_names=frozenset(),
        ) or _ADDRESS_WITH_PASSWORD.search(value) is not None

    return {name: value for name, value in environ.items() if not tells(name, value)}


def env_for_user_programs(
    environ: Mapping[str, str] | None = None,
    *,
    exact_names: Collection[str] = INTERNAL_SENSITIVE_ENV_NAMES,
    sensitive_prefixes: tuple[str, ...] = INTERNAL_SENSITIVE_ENV_PREFIXES,
    sensitive_tokens: Collection[str] = INTERNAL_SENSITIVE_ENV_TOKENS,
    protected_names: Collection[str] = PROTECTED_USER_ENV_NAMES,
    protected_prefixes: tuple[str, ...] = PROTECTED_USER_ENV_PREFIXES,
    extra_names: Collection[str] = (),
) -> dict[str, str]:
    """Return a copy of the environment for a program run on the user's behalf.

    The injected OpenBLAS thread default and its marker are left out, so the
    program gets the thread count it would have had if the user had started it
    themselves. A thread count the user set has no marker and is kept. So is
    one that no longer equals the marker: something changed it on purpose after
    injection.

    Internal N.E.K.O. and host control secrets are also scrubbed via
    ``scrub_sensitive_env`` while keeping user system, proxy, virtualenv, and
    developer variables intact.
    """
    env = dict(os.environ if environ is None else environ)
    injected = env.pop(INJECTED_THREADS_MARKER_ENV, None)
    if injected is not None and env.get(OPENBLAS_THREADS_ENV) == injected:
        del env[OPENBLAS_THREADS_ENV]
    return scrub_sensitive_env(
        env,
        exact_names=exact_names,
        sensitive_prefixes=sensitive_prefixes,
        sensitive_tokens=sensitive_tokens,
        protected_names=protected_names,
        protected_prefixes=protected_prefixes,
        extra_names=extra_names,
    )
