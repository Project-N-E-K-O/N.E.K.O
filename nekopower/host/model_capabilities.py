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

"""What is known about the model task agents use: whether it sees pictures, and how large its window is.

The keyboard-and-mouse tools work from screenshots, so they are only offered
to a task agent whose model can see them. Nothing in the configuration says
whether a model can, and asking the model costs a request, so this is how it
is decided:

* a model is taken to see pictures until its provider says otherwise. The
  agent model slot falls back to the vision model, and the keyboard-and-mouse
  loop this replaces sent screenshots to it without asking;
* when a provider says the model takes no pictures, the runtime sends that
  request once more without them and reports it (``model_capability``
  event). The model is then written down here, by its address and name,
  with what the provider said and when, and task agents started later are
  not offered the tools that need pictures. A provider that only would not
  take *those* pictures (their format, their size, how many there were) is
  not written down: that says nothing about the model;
* what was learned that way is believed for a while
  (``MODEL_IMAGE_REFUSAL_REMEMBERED_SECONDS``) and then tried again, so a
  model that was misjudged gets its tools back by itself;
* an entry can be set by hand: ``{"images": true}`` for a model keeps the
  tools on whatever a provider answered, ``{"images": false}`` keeps them
  off for good (it has no ``noted_at``, so it never lapses).

The context window a session is managed for is kept in the same entries:

* ``context_window``: what the user set for the model. Without it the
  setting ``TASK_AGENT_CONTEXT_WINDOW`` counts.
* ``learned_window``: what the model's provider said its window is, when it
  refused a request as too long (the runtime reads the number out of the
  refusal and reports it in a ``model_capability`` event). Believed for
  ``MODEL_CONTEXT_WINDOW_REMEMBERED_SECONDS``.

A session is managed for the smaller of the two (``context_window``), so a
model with a small window is not sent requests it must refuse. Nothing else
tells a model's window: the configuration has no field for it, and no table
of models is kept here.

How long a session is idle before the host sums it up is kept here too
(``idle_compact_after``): how long a provider keeps the head of a request in
its cache is a matter of the provider and the model, and that is what the time
is set against. What the user set wins; without it the setting
``TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS`` counts.

Stored in ``<data root>/nekopower/model_capabilities.json``. It is read once,
on first use, and never at startup. A file that cannot be read counts as
empty: the worst that follows is one refused request, which is how it would
have been learned anyway.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_FILE_VERSION = 1
# What an entry says about a model's window; kept when the rest of it is replaced.
_WINDOW_FIELDS = (
    "context_window",
    "learned_window",
    "window_noted_at",
    "compact_at",
    "window_reminded",
    "window_reminded_at",
    # Not of the window, but a number the user set for the model that the
    # refusal of pictures is not to take with it.
    "idle_compact_after",
    "idle_compact_off",
    # Self-learned prompt-cache support and TTL bounds (Decision 1 Option A).
    "cache_supported",
    "cache_observed_at",
    "cache_write_1h_seen",
    "cache_ttl_low",
    "cache_ttl_high",
    "cache_ttl_noted_at",
)


# What a scheme is made of: a letter, then letters, digits, "+", "-" and ".".
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")


def model_key(base_url: Any, model: Any) -> str:
    """Return the key a model is remembered by: its address and its name.

    The scheme and the host of an address are written in any case; its path
    is not, and two paths that differ by case may be two services.
    """
    address = str(base_url or "").strip().rstrip("/")
    # The first "://": a later one belongs to the path or to what follows it.
    scheme, separator, rest = address.partition("://")
    if not separator or not _SCHEME.fullmatch(scheme):
        # No scheme: the address begins with the host.
        scheme, separator, rest = "", "", address
    # The host ends where the path, the query or the fragment begins.
    ends = [at for at in (rest.find(mark) for mark in "/?#") if at != -1]
    end = min(ends) if ends else len(rest)
    authority, after = rest[:end], rest[end:]
    # Before the "@", if there is one: a name and a password, kept as written.
    credentials, at, host = authority.rpartition("@")
    return f"{scheme.lower()}{separator}{credentials}{at}{host.lower()}{after}|{str(model or '').strip()}"


class ModelCapabilityStore:
    """What was learned about models, kept across restarts."""

    def __init__(self, path: Path | Callable[[], Path]) -> None:
        self._path_source = path
        self._models: dict[str, dict[str, Any]] | None = None
        self._lock = asyncio.Lock()
        # The models whose smaller window the user is being told of this
        # moment (``claim_window_reminder``).
        self._reminding: set[str] = set()

    def _path(self) -> Path:
        source = self._path_source
        return Path(source() if callable(source) else source)

    def _read(self) -> dict[str, dict[str, Any]]:
        import json

        try:
            raw = json.loads(self._path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("the model capability file cannot be read (%s); starting empty", type(exc).__name__)
            return {}
        models = raw.get("models") if isinstance(raw, dict) else None
        if not isinstance(models, dict):
            return {}
        return {str(key): dict(value) for key, value in models.items() if isinstance(value, dict)}

    def _write(self, models: dict[str, dict[str, Any]]) -> None:
        from utils.file_utils import atomic_write_json

        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, {"version": _FILE_VERSION, "models": models})

    async def _loaded(self) -> dict[str, dict[str, Any]]:
        if self._models is None:
            async with self._lock:
                if self._models is None:
                    self._models = await asyncio.to_thread(self._read)
        return self._models

    @staticmethod
    def _lapses_at(entry: dict[str, Any]) -> int | None:
        """Return when what was learned from a refusal stops being believed; None for what a hand wrote."""
        from config.nekopower_settings import MODEL_IMAGE_REFUSAL_REMEMBERED_SECONDS

        noted_at = entry.get("noted_at")
        if entry.get("images") is not False or isinstance(noted_at, bool) or not isinstance(noted_at, (int, float)):
            return None
        return int(noted_at) + MODEL_IMAGE_REFUSAL_REMEMBERED_SECONDS

    def _believed(self, entry: dict[str, Any] | None) -> bool:
        """Whether an entry still says anything: there is one, and it has not lapsed."""
        if entry is None or not isinstance(entry.get("images"), bool):
            return False
        lapses_at = self._lapses_at(entry)
        return lapses_at is None or time.time() < lapses_at

    async def sees_images(self, base_url: Any, model: Any) -> bool:
        """Return whether pictures are sent to this model: yes, unless it is known not to take them."""
        entry = (await self._loaded()).get(model_key(base_url, model))
        if not self._believed(entry):
            return True
        return entry.get("images") is not False

    async def describe(self, base_url: Any, model: Any) -> dict[str, Any]:
        """Return what is held about a model, for showing why it is taken to see pictures or not.

        ``sees``: whether pictures are sent to it. For a model taken not to
        see them: ``source`` (``"refused"`` when a provider said so, else
        ``"set by hand"``), and for a refusal ``reason`` (what the provider
        said), ``noted_at`` and ``lapses_at`` (seconds since the epoch).
        """
        entry = (await self._loaded()).get(model_key(base_url, model))
        if not self._believed(entry) or entry.get("images") is not False:
            return {"sees": True}
        lapses_at = self._lapses_at(entry)
        if lapses_at is None:
            return {"sees": False, "source": "set by hand"}
        return {
            "sees": False,
            "source": "refused",
            "reason": str(entry.get("reason") or ""),
            "noted_at": int(entry["noted_at"]),
            "lapses_at": lapses_at,
        }

    async def note_images_refused(self, base_url: Any, model: Any, reason: Any = "") -> bool:
        """Write down that this model's provider said it takes no pictures; return whether that was new.

        ``reason`` is what the provider said, kept (shortened) so that it can
        be seen later why the model was judged this way. An entry set by hand
        stays as it is: the user knows the model, and one refusal may have
        had another cause.
        """
        models = await self._loaded()
        key = model_key(base_url, model)
        async with self._lock:
            entry = models.get(key)
            if self._believed(entry):
                # Known already, or set by hand (only a hand writes true).
                return False
            models[key] = {
                # What is known of its window is another matter and stays.
                **{name: value for name, value in (entry or {}).items() if name in _WINDOW_FIELDS},
                "images": False,
                "source": "refused",
                "noted_at": int(time.time()),
                "reason": " ".join(str(reason or "").split())[:300],
            }
            await self._save(models)
        return True

    async def _save(self, models: dict[str, dict[str, Any]]) -> None:
        """Write the file; called with the lock held. What cannot be written stays in memory."""
        from utils.asyncio_executor import to_thread_through_cancellation

        try:
            await to_thread_through_cancellation(self._write, {name: dict(value) for name, value in models.items()})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - kept in memory; written with the next change
            logger.warning("the model capability file could not be written", exc_info=True)

    # -- the context window -------------------------------------------------

    @staticmethod
    def _tokens(value: Any) -> int | None:
        """Return a window read from an entry, or None when it is not a usable number."""
        from config.nekopower_settings import TASK_AGENT_CONTEXT_WINDOW_MIN

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not math.isfinite(value) or value <= 0:
            return None
        return max(TASK_AGENT_CONTEXT_WINDOW_MIN, int(value))

    def _learned(self, entry: dict[str, Any] | None) -> int | None:
        """Return the window a provider stated for a model, while that is believed."""
        from config.nekopower_settings import MODEL_CONTEXT_WINDOW_REMEMBERED_SECONDS

        if entry is None:
            return None
        learned = self._tokens(entry.get("learned_window"))
        noted_at = entry.get("window_noted_at")
        if learned is None or isinstance(noted_at, bool) or not isinstance(noted_at, (int, float)):
            return None
        if time.time() >= noted_at + MODEL_CONTEXT_WINDOW_REMEMBERED_SECONDS:
            return None
        return learned

    async def context_window(self, base_url: Any, model: Any) -> int:
        """Return the window a session with this model is managed for, in tokens.

        What the user set for the model, else what is written down for it
        (``TASK_AGENT_KNOWN_CONTEXT_WINDOWS``), else the setting; and no
        more than the model's provider said it takes, when that is known.
        """
        entry = (await self._loaded()).get(model_key(base_url, model))
        wanted = self._tokens((entry or {}).get("context_window")) or self._default_window(model)
        learned = self._learned(entry)
        return wanted if learned is None else min(wanted, learned)

    @staticmethod
    def _default_window(model: Any) -> int:
        """Return the window a model is managed for when the user set none: its own if written down, else the setting."""
        from config.nekopower_settings import TASK_AGENT_CONTEXT_WINDOW, TASK_AGENT_KNOWN_CONTEXT_WINDOWS

        known = TASK_AGENT_KNOWN_CONTEXT_WINDOWS.get(str(model or "").strip())
        return int(known) if known else TASK_AGENT_CONTEXT_WINDOW

    async def compact_at(self, base_url: Any, model: Any, window: int | None = None) -> int:
        """Return the length of a conversation with this model from which it is summed up, in tokens.

        What the user set for the model, when that lies inside the window
        its sessions are managed for. Else the same part of that window as
        the presets are of each other (``TASK_AGENT_COMPACT_AT_TOKENS`` of
        ``TASK_AGENT_CONTEXT_WINDOW``): a window that turned out smaller
        than the one the user's number was meant for is summed up in
        proportion, not at a point beyond its end.

        ``window`` is the window a session is in fact started with, when
        that is not what ``context_window`` says (the model's configuration
        names one): the point is of that window.
        """
        from config.nekopower_settings import TASK_AGENT_COMPACT_AT_TOKENS, TASK_AGENT_CONTEXT_WINDOW

        if window is None:
            window = await self.context_window(base_url, model)
        entry = (await self._loaded()).get(model_key(base_url, model))
        wanted = self._point((entry or {}).get("compact_at"))
        if wanted is not None and wanted < window:
            return wanted
        return max(1_000, round(window * TASK_AGENT_COMPACT_AT_TOKENS / TASK_AGENT_CONTEXT_WINDOW))

    @staticmethod
    def _point(value: Any) -> int | None:
        """Return a length read from an entry, or None when it is not a usable number."""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not math.isfinite(value) or value < 1_000:
            return None
        return int(value)

    async def set_compact_at(self, base_url: Any, model: Any, tokens: int | None) -> int:
        """Set the length from which conversations with this model are summed up; None goes back to the preset.

        Returns what is used from now on (``compact_at``). Sessions that
        are open keep what they were started with.
        """
        if tokens is not None and self._point(tokens) is None:
            raise ValueError("the length a conversation is summed up from is a number of tokens, 1000 at the least")
        models = await self._loaded()
        key = model_key(base_url, model)
        async with self._lock:
            entry = dict(models.get(key) or {})
            if tokens is None:
                entry.pop("compact_at", None)
            else:
                entry["compact_at"] = self._point(tokens)
            if entry:
                models[key] = entry
            else:
                models.pop(key, None)
            await self._save(models)
        return await self.compact_at(base_url, model)

    @staticmethod
    def _idle_time(value: Any) -> float | None:
        """Return a time read from an entry, or None when it is not a usable number of seconds."""
        from config.nekopower_settings import (
            TASK_AGENT_IDLE_COMPACT_AFTER_MAX_SECONDS,
            TASK_AGENT_IDLE_COMPACT_AFTER_MIN_SECONDS,
        )

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        # The bounds first, and not ``math.isfinite``: that turns an integer into a float, which one
        # of 400 digits does not survive. A number that is no number (nan) is outside them as well.
        if not TASK_AGENT_IDLE_COMPACT_AFTER_MIN_SECONDS <= value <= TASK_AGENT_IDLE_COMPACT_AFTER_MAX_SECONDS:
            return None
        return float(value)

    async def idle_compact_after(self, base_url: Any, model: Any) -> float:
        """Return how long a session with this model is idle before the host sums it up, in seconds.

        What the user set for the model, else the setting. A number in the
        file that is no usable time (edited by hand) counts as not set.
        """
        from config.nekopower_settings import TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS

        entry = (await self._loaded()).get(model_key(base_url, model))
        set_by_user = self._idle_time((entry or {}).get("idle_compact_after"))
        return set_by_user if set_by_user is not None else float(TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS)

    async def set_idle_compact_after(self, base_url: Any, model: Any, seconds: float | None) -> float:
        """Set how long sessions with this model are idle before the host sums them up; None goes back to the setting.

        Returns what is used from now on (``idle_compact_after``). A
        session that is already waiting for its time keeps the time it was
        given; the next one that is let go gets the new one.
        """
        if seconds is not None and self._idle_time(seconds) is None:
            from config.nekopower_settings import (
                TASK_AGENT_IDLE_COMPACT_AFTER_MAX_SECONDS,
                TASK_AGENT_IDLE_COMPACT_AFTER_MIN_SECONDS,
            )

            raise ValueError(
                "the time a session is idle before it is summed up is between "
                f"{TASK_AGENT_IDLE_COMPACT_AFTER_MIN_SECONDS:g} and {TASK_AGENT_IDLE_COMPACT_AFTER_MAX_SECONDS:g} seconds"
            )
        models = await self._loaded()
        key = model_key(base_url, model)
        async with self._lock:
            entry = dict(models.get(key) or {})
            if seconds is None:
                entry.pop("idle_compact_after", None)
            else:
                entry["idle_compact_after"] = self._idle_time(seconds)
            if entry:
                models[key] = entry
            else:
                models.pop(key, None)
            await self._save(models)
        return await self.idle_compact_after(base_url, model)

    async def idle_compact_on(self, base_url: Any, model: Any) -> bool:
        """Return whether sessions with this model are summed up when they have been idle. On unless the user switched it off."""
        entry = (await self._loaded()).get(model_key(base_url, model))
        return (entry or {}).get("idle_compact_off") is not True

    async def set_idle_compact_on(self, base_url: Any, model: Any, on: bool) -> bool:
        """Switch summing up idle sessions with this model on or off; returns ``idle_compact_on``.

        Off, a session that is waiting for its time is not summed up when
        the time comes: what an idle session costs to sum up is saved, and
        the next commission in it sends all that was said, with no cache
        left to read it from. How long a session is idle before it is
        summed up (``set_idle_compact_after``) is kept beside it.
        """
        if not isinstance(on, bool):
            raise ValueError("summing up idle sessions is switched on or off")
        models = await self._loaded()
        key = model_key(base_url, model)
        async with self._lock:
            entry = dict(models.get(key) or {})
            if on:
                entry.pop("idle_compact_off", None)
            else:
                entry["idle_compact_off"] = True
            if entry:
                models[key] = entry
            else:
                models.pop(key, None)
            await self._save(models)
        return await self.idle_compact_on(base_url, model)

    async def claim_window_reminder(self, base_url: Any, model: Any) -> int | None:
        """Return the window the user is to be told of for this model, to whoever asks first. Once.

        A model whose window was learned to be smaller than its sessions
        were managed for is managed for the smaller one from then on, by
        itself. The user is told so once for each model, to set the model's
        context length themselves: what was learned lapses, and may be
        further from the truth than what they know. None when nothing was
        learned, when they were told already, or when someone is telling
        them this moment.

        Whoever gets the window tells the user and then says so
        (``confirm_window_reminder``), or gives it back
        (``unclaim_window_reminder``). That the user was told is written
        down only then: a process that ends in between tells them once
        more the next time, and never not at all. Setting the window
        (``set_context_window``) clears the record: a model that turns out
        smaller again after that is told of again. It also takes back what
        was handed out here and not yet confirmed: that is of a window the
        user has looked at since, and is not put on record.
        """
        models = await self._loaded()
        key = model_key(base_url, model)
        async with self._lock:
            entry = models.get(key) or {}
            learned = self._learned(entry)
            if learned is None or entry.get("window_reminded_at") is not None or key in self._reminding:
                return None
            self._reminding.add(key)
        return learned

    async def confirm_window_reminder(self, base_url: Any, model: Any, window: int) -> None:
        """Put on record that the user was told of a model's window (``claim_window_reminder``), and of which."""
        models = await self._loaded()
        key = model_key(base_url, model)
        async with self._lock:
            if key not in self._reminding:
                # The user set the model's window while they were being
                # told: what they were told of is done with.
                return
            self._reminding.discard(key)
            entry = dict(models.get(key) or {})
            entry["window_reminded"] = int(window)
            entry["window_reminded_at"] = int(time.time())
            models[key] = entry
            await self._save(models)

    def unclaim_window_reminder(self, base_url: Any, model: Any) -> None:
        """Give back what ``claim_window_reminder`` handed out: the user was not told after all."""
        self._reminding.discard(model_key(base_url, model))

    async def describe_window(self, base_url: Any, model: Any) -> dict[str, Any]:
        """Return what decides a model's window, for showing it.

        ``window`` (what is used), ``default`` (what it is when the user set
        none: the model's own if that is written down, else the setting),
        ``set`` (what the user set, or None), and ``learned`` with ``learned_at`` and
        ``lapses_at`` when a provider stated one that is still believed.
        ``compact_at`` (the length a conversation is summed up from) and
        ``compact_at_set`` (what the user set for it, or None).
        ``idle_compact_after`` (how long a session is idle before it is
        summed up, in seconds) and ``idle_compact_after_set`` (what the
        user set for it, or None); ``idle_compact_on`` (False when the
        user switched that off for the model). ``reminded``
        and ``reminded_at`` when the user was told that the model's window
        is smaller than was assumed: the window they were told of.
        """
        from config.nekopower_settings import MODEL_CONTEXT_WINDOW_REMEMBERED_SECONDS

        entry = (await self._loaded()).get(model_key(base_url, model))
        described: dict[str, Any] = {
            "window": await self.context_window(base_url, model),
            "default": self._default_window(model),
            "set": self._tokens((entry or {}).get("context_window")),
            "compact_at": await self.compact_at(base_url, model),
            "compact_at_set": self._point((entry or {}).get("compact_at")),
            "idle_compact_after": await self.idle_compact_after(base_url, model),
            "idle_compact_after_set": self._idle_time((entry or {}).get("idle_compact_after")),
            "idle_compact_on": (entry or {}).get("idle_compact_off") is not True,
        }
        if entry is not None and entry.get("window_reminded_at") is not None:
            described["reminded"] = entry.get("window_reminded")
            described["reminded_at"] = int(entry["window_reminded_at"])
        learned = self._learned(entry)
        if learned is not None and entry is not None:
            described["learned"] = learned
            described["learned_at"] = int(entry["window_noted_at"])
            described["lapses_at"] = int(entry["window_noted_at"]) + MODEL_CONTEXT_WINDOW_REMEMBERED_SECONDS
        return described

    async def set_context_window(self, base_url: Any, model: Any, tokens: int | None) -> int:
        """Set the window sessions with this model are managed for; None goes back to the setting.

        Returns what is used from now on (``context_window``). Sessions
        that are open keep the window they were started with.
        """
        if tokens is not None and self._tokens(tokens) is None:
            raise ValueError("a context window is a positive number of tokens")
        models = await self._loaded()
        key = model_key(base_url, model)
        async with self._lock:
            entry = dict(models.get(key) or {})
            if tokens is None:
                entry.pop("context_window", None)
            else:
                entry["context_window"] = self._tokens(tokens)
            # The user has looked at it: what they were told is done with,
            # and so is what they are being told this moment.
            entry.pop("window_reminded", None)
            entry.pop("window_reminded_at", None)
            self._reminding.discard(key)
            if entry:
                models[key] = entry
            else:
                models.pop(key, None)
            await self._save(models)
        return await self.context_window(base_url, model)

    async def note_context_window(self, base_url: Any, model: Any, tokens: Any) -> bool:
        """Write down the window a model's provider stated when it refused a request as too long.

        Returns whether that changed what is known. A smaller number
        replaces a larger one that is still believed, never the other way
        round: a provider states its limit, and the one that bites is the
        smallest it stated.
        """
        stated = self._tokens(tokens)
        if stated is None:
            return False
        models = await self._loaded()
        key = model_key(base_url, model)
        async with self._lock:
            entry = dict(models.get(key) or {})
            known = self._learned(entry)
            if known is not None and known <= stated:
                return False
            entry["learned_window"] = stated
            entry["window_noted_at"] = int(time.time())
            models[key] = entry
            await self._save(models)
        return True

    # -- self-learning prompt-cache TTL (Decision 1 Option A) ---------------

    @staticmethod
    def _is_native_anthropic(dialect: Any) -> bool:
        """The named Claude provider: Anthropic's own cache TTLs are known only there.

        Not the custom ``anthropic`` protocol, which usually points at a
        gateway with its own cache behaviour (the cache probe in ChatAnthropic
        draws the same line)."""
        from config.providers import normalize_api_dialect

        return normalize_api_dialect(dialect) == "claude"

    @staticmethod
    def _fresh_ttl_bounds(entry: dict[str, Any] | None, *, now: float | None = None) -> tuple[float | None, float | None]:
        """Return fresh ``(ttl_low, ttl_high)`` bounds, or ``(None, None)`` once expired."""
        from config.nekopower_settings import (
            MODEL_CACHE_TTL_MAX_SECONDS,
            MODEL_CACHE_TTL_MIN_SECONDS,
            MODEL_CACHE_TTL_REMEMBERED_SECONDS,
        )

        if not entry:
            return None, None
        noted_at = entry.get("cache_ttl_noted_at")
        if isinstance(noted_at, bool) or not isinstance(noted_at, (int, float)):
            return None, None
        current = time.time() if now is None else now
        if current >= float(noted_at) + MODEL_CACHE_TTL_REMEMBERED_SECONDS:
            return None, None

        def _valid_bound(value: Any) -> float | None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            if not math.isfinite(value) or value <= 0:
                return None
            return max(MODEL_CACHE_TTL_MIN_SECONDS, min(MODEL_CACHE_TTL_MAX_SECONDS, float(value)))

        low = _valid_bound(entry.get("cache_ttl_low"))
        high = _valid_bound(entry.get("cache_ttl_high"))
        if low is not None and high is not None and low > high:
            return low, None
        return low, high

    async def observe_cache_usage(
        self,
        base_url: Any,
        model: Any,
        *,
        gap_seconds: float | None = None,
        cache_read: int = 0,
        cache_write: int = 0,
        cache_write_1h: int | None = None,
        now: float | None = None,
    ) -> bool:
        """Record real prompt-cache usage and update bidirectional ``[ttl_low, ttl_high]`` bounds.

        Returns True when stored capability state changed. A cache hit after an
        idle ``gap_seconds`` raises ``cache_ttl_low`` (freely past 24 minutes up
        to ``MODEL_CACHE_TTL_MAX_SECONDS``); a cache miss on a caching model
        tightens ``cache_ttl_high`` (floored at ``MODEL_CACHE_TTL_MIN_SECONDS``).
        """
        from config.nekopower_settings import (
            MODEL_CACHE_TTL_MAX_SECONDS,
            MODEL_CACHE_TTL_MIN_SECONDS,
            MODEL_CACHE_TTL_REMEMBERED_SECONDS,
        )

        if not str(model or "").strip():
            return False
        models = await self._loaded()
        key = model_key(base_url, model)
        current = time.time() if now is None else float(now)
        observed_1h = isinstance(cache_write_1h, int) and cache_write_1h > 0
        observed_cache = cache_read > 0 or cache_write > 0 or observed_1h
        valid_gap = (
            gap_seconds is not None
            and not isinstance(gap_seconds, bool)
            and math.isfinite(gap_seconds)
            and gap_seconds >= 30.0
        )

        async with self._lock:
            entry = dict(models.get(key) or {})
            before = dict(entry)
            prev_supported = entry.get("cache_supported")
            prev_obs_at = entry.get("cache_observed_at")
            if (
                isinstance(prev_obs_at, (int, float))
                and not isinstance(prev_obs_at, bool)
                and current >= float(prev_obs_at) + MODEL_CACHE_TTL_REMEMBERED_SECONDS
            ):
                prev_supported = None

            if observed_cache:
                entry["cache_supported"] = True
                entry["cache_observed_at"] = int(current)
            elif prev_supported is None:
                entry["cache_supported"] = False
                entry["cache_observed_at"] = int(current)

            if observed_1h:
                entry["cache_write_1h_seen"] = True

            if valid_gap and (observed_cache or entry.get("cache_supported") is True):
                low, high = self._fresh_ttl_bounds(entry, now=current)
                if low is None and high is None:
                    # Drop any expired stored bounds before writing a fresh
                    # observation so stale values cannot be resurrected by the
                    # updated ``cache_ttl_noted_at`` timestamp.
                    entry.pop("cache_ttl_low", None)
                    entry.pop("cache_ttl_high", None)
                clamped_gap = max(MODEL_CACHE_TTL_MIN_SECONDS, min(MODEL_CACHE_TTL_MAX_SECONDS, float(gap_seconds)))
                if cache_read > 0:
                    # Observed a warm hit after ``gap_seconds``: true TTL is at least this long.
                    new_low = clamped_gap if low is None else max(low, clamped_gap)
                    entry["cache_ttl_low"] = round(new_low, 1)
                    if high is not None and high < new_low:
                        entry.pop("cache_ttl_high", None)
                    elif high is not None:
                        entry["cache_ttl_high"] = round(high, 1)
                    entry["cache_ttl_noted_at"] = int(current)
                elif entry.get("cache_supported") is True and float(gap_seconds) >= MODEL_CACHE_TTL_MIN_SECONDS:
                    # Cache missed on a caching endpoint after an idle gap: tighten upper bound.
                    new_high = clamped_gap if high is None else min(high, clamped_gap)
                    entry["cache_ttl_high"] = round(new_high, 1)
                    if low is not None and low >= new_high:
                        # A miss at ``new_high`` invalidates any previous lower bound >= ``new_high``.
                        entry.pop("cache_ttl_low", None)
                    elif low is not None:
                        entry["cache_ttl_low"] = round(low, 1)
                    entry["cache_ttl_noted_at"] = int(current)

            if entry == before:
                return False
            models[key] = entry
            await self._save(models)
        return True

    async def cache_ttl_info(
        self, base_url: Any, model: Any, *, dialect: Any = None, now: float | None = None,
    ) -> dict[str, Any]:
        """Return cache support status, learned ``[ttl_low, ttl_high]``, and warm sidecar schedule.

        ``dialect`` is the slot's request dialect (``api_protocol``); Anthropic's
        own gets its documented cache lifetime as the prior."""
        from config.nekopower_settings import (
            MODEL_CACHE_TTL_ANTHROPIC_1H_SECONDS,
            MODEL_CACHE_TTL_ANTHROPIC_5M_SECONDS,
            MODEL_CACHE_TTL_MIN_SECONDS,
            MODEL_CACHE_TTL_PRECOMPACT_RATIO,
            MODEL_CACHE_TTL_REMEMBERED_SECONDS,
            TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS,
        )

        entry = (await self._loaded()).get(model_key(base_url, model))
        current = time.time() if now is None else now
        user_after = self._idle_time((entry or {}).get("idle_compact_after"))
        supported: bool | None = None
        if entry is not None and isinstance(entry.get("cache_supported"), bool):
            obs_at = entry.get("cache_observed_at")
            if (
                not isinstance(obs_at, bool)
                and isinstance(obs_at, (int, float))
                and current < float(obs_at) + MODEL_CACHE_TTL_REMEMBERED_SECONDS
            ):
                supported = entry["cache_supported"]

        low, high = self._fresh_ttl_bounds(entry, now=current)
        if user_after is not None:
            return {
                "cache_supported": supported,
                "ttl_low": low,
                "ttl_high": high,
                "estimated_ttl": user_after,
                "idle_after": user_after,
                "source": "user",
            }
        if low is not None and high is not None:
            est = (low + high) / 2.0
            idle_after = max(MODEL_CACHE_TTL_MIN_SECONDS, est * MODEL_CACHE_TTL_PRECOMPACT_RATIO)
            return {
                "cache_supported": supported,
                "ttl_low": low,
                "ttl_high": high,
                "estimated_ttl": round(est, 1),
                "idle_after": round(idle_after, 1),
                "source": "learned",
            }
        if low is not None:
            # Known to stay warm at least ``low`` seconds (may exceed 24m); fire warm sidecar near ``low``.
            idle_after = max(MODEL_CACHE_TTL_MIN_SECONDS, low * 0.90)
            return {
                "cache_supported": supported,
                "ttl_low": low,
                "ttl_high": None,
                "estimated_ttl": round(low, 1),
                "idle_after": round(idle_after, 1),
                "source": "learned",
            }
        if high is not None:
            idle_after = max(MODEL_CACHE_TTL_MIN_SECONDS, high * MODEL_CACHE_TTL_PRECOMPACT_RATIO)
            return {
                "cache_supported": supported,
                "ttl_low": None,
                "ttl_high": high,
                "estimated_ttl": round(high, 1),
                "idle_after": round(idle_after, 1),
                "source": "learned",
            }
        if self._is_native_anthropic(dialect):
            prior = (
                MODEL_CACHE_TTL_ANTHROPIC_1H_SECONDS
                if (entry or {}).get("cache_write_1h_seen") is True
                else MODEL_CACHE_TTL_ANTHROPIC_5M_SECONDS
            )
            idle_after = max(MODEL_CACHE_TTL_MIN_SECONDS, prior * MODEL_CACHE_TTL_PRECOMPACT_RATIO)
            return {
                "cache_supported": supported,
                "ttl_low": None,
                "ttl_high": None,
                "estimated_ttl": prior,
                "idle_after": round(idle_after, 1),
                "source": "anthropic_prior",
            }
        default_after = float(TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS)
        return {
            "cache_supported": supported,
            "ttl_low": None,
            "ttl_high": None,
            "estimated_ttl": default_after,
            "idle_after": default_after,
            "source": "default",
        }
