"""One process-wide, non-waiting model budget for background calls."""

from __future__ import annotations

import asyncio
import os
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from threading import Lock


def _limit(key: str, default: int, *, maximum=3600) -> int:
    try:
        value = int(os.environ.get(key, str(default)))
    except ValueError:
        return 0
    return value if 0 <= value <= maximum else 0


WINDOW_SECONDS = 3600
_INTENT_EXPLORATION_LIMIT = 4
_INTENT_EXPLORATION_GAP = WINDOW_SECONDS / _INTENT_EXPLORATION_LIMIT
RECENT_ROLE_LIMIT = 256  # Idle counters per external kind, separate from latency sampling.
# These producers keep their own cadence. Their calls only occupy a slot.
_EXTERNAL_QUOTAS = {
    "proactive": "proactive_round",
    "game": "game_round",
    "watch_live": "watch_scene",
    "caption_review": "browser_player",
    "research": "research_session",
}


def caption_limit() -> int:
    return _limit("NEKO_BROWSER_CAPTION_LIMIT", 360)


def deliberation_limit() -> int:
    return _limit("NEKO_DELIBERATION_LIMIT", 12)


@dataclass(slots=True)
class _Counts:
    active: int = 0
    rolling: int = 0
    attempts: int = 0
    busy: int = 0
    limited: int = 0
    local_refused: int = 0
    cancelled: int = 0
    failed: int = 0
    usage_reports: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cache_read_reports: int = 0
    cache_write_tokens: int = 0
    cache_write_reports: int = 0

    def add_receipt(self, inputs, outputs, cached, written):
        self.usage_reports += 1
        self.input_tokens += inputs
        self.output_tokens += outputs
        if type(cached) is int and cached >= 0:
            self.cached_tokens += cached
            self.cache_read_reports += 1
        if type(written) is int and written >= 0:
            self.cache_write_tokens += written
            self.cache_write_reports += 1


class InferenceBudget:
    """Share slots across event loops and roles. Never queue stale background work."""

    def __init__(self, *, clock=time.monotonic, max_concurrent=2, deliberations=None, role_limits=None):
        limits = {
            "deliberation": deliberation_limit() if deliberations is None else deliberations,
            "intent": _limit("NEKO_INTENT_LIMIT", 12),
        }
        local = {**limits, **(role_limits or {})}
        if (type(max_concurrent) is not int or max_concurrent < 1 or local.keys() != limits.keys()
                or any(type(n) is not int or not 0 <= n <= 3600 for n in (*local.values(), *limits.values()))):
            raise ValueError("invalid background inference limits")
        for kind in _EXTERNAL_QUOTAS:
            limits[kind] = local[kind] = None
        self._clock = clock
        self._lock = Lock()
        self._max = max_concurrent
        self._preparing = self._setup_busy = 0
        self._setup_limit = 2 * max_concurrent
        self._limits, self._local = limits, local
        self._total = self._empty()
        self._roles = {}
        # Diagnostics alone must not keep a role in the scheduling or fairness
        # tables. Move the same counters back on the next admitted request.
        self._recent: dict[str, OrderedDict[str, tuple[float, _Counts]]] = {
            kind: OrderedDict() for kind in _EXTERNAL_QUOTAS
        }
        self._starts = deque()
        self._intent_explorations: deque[float] = deque()
        self._peak = 0
        self._priority_until = self._next_priority = float("-inf")
        self._last_explicit = None
        self._contenders: dict[str, str] = {}
        self._yielding: set[str] = set()
        self._served: dict[str, tuple[int, int]] = {}
        self._round = 0
        self._turn = 0
        self._peer_busy_until = float("-inf")
        self._latencies = {kind: deque(maxlen=256) for kind in limits}

    def _empty(self):
        return {kind: _Counts() for kind in self._limits}

    def _standard_active(self):
        return sum(row.active for row in self._total.values())

    def _expire(self, now):
        for recent in self._recent.values():
            while recent and next(iter(recent.values()))[0] <= now - WINDOW_SECONDS:
                recent.popitem(last=False)
        while self._intent_explorations and self._intent_explorations[0] <= now - WINDOW_SECONDS:
            self._intent_explorations.popleft()
        while self._starts and self._starts[0][0] <= now - WINDOW_SECONDS:
            _, role, kind = self._starts.popleft()
            self._total[kind].rolling -= 1
            self._roles[role][kind].rolling -= 1
            self._forget_idle(role)

    def _forget_idle(self, role):
        counts = self._roles[role]
        if not any(row.rolling or row.active for row in counts.values()):
            del self._roles[role]
            self._served.pop(role, None)
            if self._last_explicit == role:
                self._last_explicit = None

    def contend(self, request_id: str, role_id: str):
        """Track only submitted explicit jobs until dispatch or retirement. No queue."""
        with self._lock:
            self._contenders[request_id] = role_id

        def withdraw():
            with self._lock:
                self._withdraw(request_id)

        return withdraw

    def _withdraw(self, request_id: str):
        self._contenders.pop(request_id, None)
        self._yielding.discard(request_id)

    def _eligible_roles(self, *, include_yielding=False):
        limit = self._local["deliberation"]
        if not limit:
            return set()
        return {peer for key, peer in self._contenders.items()
                if include_yielding or key not in self._yielding
                if peer not in self._roles or self._roles[peer]["deliberation"].rolling < limit}

    def defer(self, request_id: str):
        with self._lock:
            if request_id in self._contenders:
                self._yielding.add(request_id)

    def preparing_peer(self, request_id: str) -> bool:
        with self._lock:
            return request_id in self._yielding and self._yielded_slots() > 0

    def _yielded_slots(self):
        # Protect only this hop, only while another eligible peer is still
        # waiting. No reservation survives its dispatch or cancellation.
        if not self._yielding:
            return 0
        return self._contested_slots(self._eligible_roles())

    def _contested_slots(self, waiting):
        return min(len(waiting), max(0, self._places()))

    def _places(self):
        kind = "deliberation"
        return min(self._max - self._standard_active(), self._limits[kind] - self._total[kind].rolling)

    def yield_to_peer(self, role_id: str) -> bool:
        """Give each waiting role a turn before another win, breaking ties by recency."""
        with self._lock:
            now = self._clock()
            self._expire(now)
            free = self._places()
            if free <= 0:
                return False
            turn = self._served.get(role_id, (0, 0))
            if sum(self._served.get(peer, (0, 0)) < turn for peer in self._eligible_roles()) >= free:
                return True
            # Preserve a single scheduling hop for a recent collision when no
            # peers have submitted yet. This neither holds a slot nor retries.
            return (len(self._contenders) <= 1 and role_id == self._last_explicit
                    and now < self._peer_busy_until)

    @contextmanager
    def attempt(self, role_id, kind, *, spend=None):
        """Keep the boolean interface for callers that only need a yes/no decision."""
        with self.admission(role_id, kind, spend=spend) as decision:
            yield decision == "admitted"

    def admission(self, role_id, kind, *, spend=None, explicit=False, contender_id=None):
        """Enter at dispatch. Optional spend is a local, synchronous, non-reentrant debit."""
        return self._admission(role_id, kind, spend=spend, explicit=explicit, contender_id=contender_id)

    @contextmanager
    def prepare_deliberation(self):
        """Bound SDK constructors across roles, separately from model sends. Never enqueue."""
        with self._lock:
            accepted = self._preparing < self._setup_limit
            if accepted:
                self._preparing += 1
            else:
                self._setup_busy += 1
        try:
            yield accepted
        finally:
            if accepted:
                with self._lock:
                    self._preparing -= 1

    def _exploration(self, continuation, *, spend):
        # Called under the same lock as admission. Parameter extraction costs a
        # second request but belongs to the same opportunity, not another turn.
        now = self._clock()
        starts = self._intent_explorations
        if (len(starts) >= _INTENT_EXPLORATION_LIMIT
                or (not continuation and starts and now - starts[-1] < _INTENT_EXPLORATION_GAP)):
            return False
        if spend:
            starts.append(now)
        return True

    def intent_available(self, role_id, *, explore=False, continuation=False):
        def check():
            return not explore or self._exploration(continuation, spend=False)

        with self._admission(role_id, "intent", check_only=check) as decision:
            return decision == "available"

    def intent_attempt(self, role_id, *, explore, continuation):
        def spend():
            return not explore or self._exploration(continuation, spend=True)

        return self.attempt(role_id, "intent", spend=spend)

    def preflight_external(self, role_id, kind):
        """Availability only for a task whose cadence is controlled by its producer."""
        if kind not in _EXTERNAL_QUOTAS:
            raise ValueError("expected a source-controlled request")
        with self._admission(role_id, kind, check_only=lambda: True) as decision:
            return decision

    def preflight_deliberation(self, role_id, *, explicit, available):
        """Skip client creation when already full. A pass reserves no slot or call."""
        if not callable(available):
            raise TypeError("a local availability check is required")
        with self._admission(role_id, "deliberation", explicit=explicit, check_only=available) as decision:
            return decision

    @contextmanager
    def _admission(self, role_id, kind, *, spend=None, explicit=False, contender_id=None, check_only=None):
        if not isinstance(role_id, str) or not role_id or kind not in self._limits:
            raise ValueError("invalid background request")
        decision = "budget"
        with self._lock:
            if contender_id is not None:
                # A second loop must see the explicit claim or the outcome of
                # this dispatch, never a free slot between the two.
                if kind != "deliberation" or self._contenders.get(contender_id) != role_id:
                    raise ValueError("invalid deliberation contender")
                self._withdraw(contender_id)
                explicit = True
            priority = explicit and kind == "deliberation"
            now = self._clock()
            self._expire(now)
            role = self._roles.get(role_id) or self._empty()
            recent = self._recent.get(kind)
            prior = recent.get(role_id) if recent is not None else None
            rows = self._total[kind], prior[1] if prior else role[kind]
            active = self._standard_active()
            reserved = not priority and now < self._priority_until
            metered_here = self._limits[kind] is not None
            limited = metered_here and (rows[0].rolling >= self._limits[kind] or rows[1].rolling >= self._local[kind])
            busy = active >= self._max - int(reserved)
            if not priority and self._contenders and not limited:
                # A submitted question can still be preparing while a later
                # optional call reaches dispatch. Protect only usable slots,
                # once per eligible role, until dispatch or withdrawal.
                # Yielding gives a peer the first turn. The user is still
                # waiting through setup, so later optional work must also yield.
                waiting = self._eligible_roles(include_yielding=True)
                if kind == "deliberation":
                    busy |= (self._limits[kind] - rows[0].rolling <= len(waiting)
                             or role_id in waiting and self._local[kind] - rows[1].rolling == 1)
                busy |= active >= self._max - self._contested_slots(waiting)
            if limited:
                for row in rows:
                    row.limited += 1
            elif busy:
                decision = "busy"
                # Give the next explicit request one chance at a released slot.
                if priority and role_id != self._last_explicit:
                    self._peer_busy_until = now + 1
                if priority and now >= self._next_priority:
                    self._priority_until = now + 1
                    self._next_priority = now + 10
                for row in rows:
                    row.busy += 1
            elif check_only is not None:
                if check_only():
                    decision = "available"
                else:
                    for row in rows:
                        row.local_refused += 1
            elif spend is None or spend() is True:
                if prior is not None:
                    role[kind] = recent.pop(role_id)[1]
                self._roles[role_id] = role
                if metered_here:
                    self._starts.append((now, role_id, kind))
                for row in rows:
                    row.active += 1
                    row.rolling += int(metered_here)
                    row.attempts += 1
                self._peak = max(self._peak, self._standard_active())
                decision = "admitted"
                if priority:
                    self._turn += 1
                    # Allow a one-round lag for peers winning a later slot
                    # in the same burst. Idle roles cannot bank more credit.
                    won = self._served.get(role_id, (0, 0))[0]
                    self._round = max(self._round, won + 1)
                    self._served[role_id] = max(self._round - 1, won + 1), self._turn
                    self._last_explicit = role_id
                    self._priority_until = self._peer_busy_until = now
            else:
                for row in rows:
                    row.local_refused += 1
        outcome = None
        try:
            yield decision
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "failed"
            raise
        finally:
            if decision == "admitted":
                elapsed = max(0, self._clock() - now)
                with self._lock:
                    self._latencies[kind].append(elapsed)
                    for row in rows:
                        row.active -= 1
                        if outcome:
                            setattr(row, outcome, getattr(row, outcome) + 1)
                    if recent is not None and not rows[1].active:
                        # Only the last concurrent release starts the idle window.
                        recent[role_id] = self._clock(), rows[1]
                        role[kind] = _Counts()
                        if len(recent) > RECENT_ROLE_LIMIT:
                            recent.popitem(last=False)
                    self._forget_idle(role_id)

    def record_usage(self, role_id, kind, *, input_tokens, output_tokens, cached_tokens=None, cache_write_tokens=None):
        """Optional local counters only. Never write another TokenTracker record."""
        if any(type(n) is not int or n < 0 for n in (input_tokens, output_tokens)):
            return
        with self._lock:
            role = self._roles.get(role_id)
            if role is not None and kind in role and role[kind].active:
                for row in (self._total[kind], role[kind]):
                    row.add_receipt(input_tokens, output_tokens, cached_tokens, cache_write_tokens)

    def _snapshot(self, rows, *, local):
        limits = self._local if local else self._limits
        result = {kind: {**asdict(row), "limit": limits[kind]} for kind, row in rows.items()}
        for kind, owner in _EXTERNAL_QUOTAS.items():
            result[kind].update(rolling=None, quota_owner=owner)
        return result

    def diagnostics(self):
        """Process-wide occupancy and recent completed slot times, including failed attempts."""
        with self._lock:
            self._expire(self._clock())
            rows = self._snapshot(self._total, local=False)
            active = self._standard_active()
            samples = {k: list(values) for k, values in self._latencies.items()}
            peak = self._peak
            preparing, setup_busy = self._preparing, self._setup_busy
        for kind, values in samples.items():
            values.sort()
            n = len(values)
            rows[kind]["slot_ms"] = {
                "samples": n,
                "p50": round(values[(50 * n - 1) // 100] * 1000, 3) if n else None,
                "p95": round(values[(95 * n - 1) // 100] * 1000, 3) if n else None,
            }
        return {
            "active": active,
            "peak_active": peak,
            "deliberation_setup": {
                "active": preparing, "busy": setup_busy, "limit": self._setup_limit,
            },
            "max_concurrent": self._max,
            "window_seconds": WINDOW_SECONDS,
            "classes": rows,
        }

    def snapshot(self, role_id=None):
        """No identifiers in results. External counters expire after an idle window."""
        with self._lock:
            self._expire(self._clock())
            if role_id is None:
                return self._snapshot(self._total, local=False)
            rows = self._roles[role_id].copy() if role_id in self._roles else self._empty()
            for kind, recent in self._recent.items():
                if role_id in recent:
                    rows[kind] = recent[role_id][1]
            return self._snapshot(rows, local=True)


inference_budget = InferenceBudget()
