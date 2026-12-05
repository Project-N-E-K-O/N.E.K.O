# -*- coding: utf-8 -*-
"""Unit tests for memory.user_directives: persistence, migration and prompt injection.

Contract groups:

1. UserDirectivesManager.record refreshes last_seen + expire_at + hit_count
   on matching (kind,term.casefold()), rather than inserting another entry.
2. TTL: entries disappear from get_active after USER_DIRECTIVE_TTL_SECONDS;
   purge_expired deletes and persists expired entries.
3. Pending injection: the in-process flag, and entries another process wrote
   to the shared file (take_pending_injection reads the file).
4. render_prompt_block joins active terms into a system-prompt segment with the correct
   language header; empty lists return \"\".
5. Schema-2 migration: rule-extracted entries (source "regex") are dropped once.
6. find_directive_term_hits: the one matching rule for hard consumers.
"""
from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

import pytest

from config import (
    USER_DIRECTIVE_MAX_STORED,
    USER_DIRECTIVE_TTL_MAX_SECONDS,
    USER_DIRECTIVE_TTL_SECONDS,
)
from config.prompts.prompts_directives import render_directives_block
from memory.user_directives import _effective_ttl


# ── helpers ──────────────────────────────────────────────────────────


def _build_manager(tmp_path):
    """Construct a UserDirectivesManager bound to ``tmp_path`` so json
    round-trips through real disk I/O."""
    from memory.user_directives import UserDirectivesManager

    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    mgr = UserDirectivesManager()
    mgr._config_manager = cm
    return mgr


def _read_file(tmp_path, name) -> dict:
    p = os.path.join(str(tmp_path), name, "user_directives.json")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ── 2. record dedup + refresh ────────────────────────────────────


def test_record_dedup_refreshes_existing(tmp_path):
    """Second match of (kind,term.casefold()) increments hit_count and refreshes last_seen."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    first = mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=1000.0)
    assert first["hit_count"] == 1
    assert first["last_seen_at"] == 1000.0
    assert first["expire_at"] == 1000.0 + USER_DIRECTIVE_TTL_SECONDS

    second = mgr.record(name, locale="en", kind="ban_topic", term="加班", now=2000.0)
    assert second["hit_count"] == 2
    assert second["last_seen_at"] == 2000.0
    # Renewal uses the incremented count: this repetition itself proves the user repeated
    # the instruction, so count it immediately rather than waiting for another hit.
    assert second["expire_at"] == 2000.0 + _effective_ttl(2)
    # Preserve the initial locale as a diagnostic signal.
    assert second["locale"] == "zh"

    # Only one disk entry.
    data = _read_file(tmp_path, name)
    assert len(data["directives"]) == 1


# -- 2b. TTL increases with repetition and is capped. --


def test_effective_ttl_grows_with_hits_and_caps():
    """Repeats buy a longer window, and the growth must be capped."""
    # Do not copy implementation formulas into assertions, making constant changes automatically pass mutation tests.
    # Pin three properties: initial TTL equals base, increases strictly to the cap, and stops there.
    assert _effective_ttl(1) == USER_DIRECTIVE_TTL_SECONDS
    # Strictly increasing until the cap.
    growing = [_effective_ttl(h) for h in range(1, 12)]
    assert growing == sorted(growing)
    assert growing[1] > growing[0], "重复一次必须比只说一次记得久"
    # Arbitrarily large counts never exceed the cap and can actually reach it.
    assert _effective_ttl(10_000) == USER_DIRECTIVE_TTL_MAX_SECONDS
    assert max(growing) == USER_DIRECTIVE_TTL_MAX_SECONDS, (
        "递增必须能在合理次数内达到封顶，否则封顶常量形同虚设"
    )
    # Constant relationship guards MAX below the base value.
    assert USER_DIRECTIVE_TTL_MAX_SECONDS > USER_DIRECTIVE_TTL_SECONDS
    # Dirty input does not crash; fall back to the base window.
    assert _effective_ttl(None) == USER_DIRECTIVE_TTL_SECONDS
    assert _effective_ttl("abc") == USER_DIRECTIVE_TTL_SECONDS
    assert _effective_ttl(0) == USER_DIRECTIVE_TTL_SECONDS
    assert _effective_ttl(-5) == USER_DIRECTIVE_TTL_SECONDS


def test_repeated_directive_outlives_a_one_off(tmp_path):
    """Behavioural: a twice-said directive outlives a once-said one."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=0.0)
    mgr.record(name, locale="zh", kind="ban_topic", term="股票", now=0.0)
    # Repeat the overtime topic.
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=1.0)

    # Just beyond base TTL, once-mentioned stocks expire while twice-mentioned overtime remains.
    later = USER_DIRECTIVE_TTL_SECONDS + 100.0
    terms = {e["term"] for e in mgr.get_active(name, now=later)}
    assert terms == {"加班"}


def test_normalize_entry_backfills_ttl_from_hit_count(tmp_path):
    """Backfilled expire_at must use the row's own hit_count, not the base TTL."""
    # Legacy files lack expire_at; backfilling N-hit instructions as single-hit ones
    # would immediately reduce renewal duration after restart.
    from memory.user_directives import _normalize_entry

    entry = _normalize_entry({
        "term": "加班", "kind": "ban_topic",
        "created_at": 0.0, "last_seen_at": 100.0, "hit_count": 4,
    })
    assert entry is not None
    assert entry["expire_at"] == 100.0 + _effective_ttl(4)
    assert entry["expire_at"] > 100.0 + USER_DIRECTIVE_TTL_SECONDS


# -- 2c. Persisted-entry cap with oldest-first rotation. --


def test_stored_cap_rotates_oldest_first(tmp_path):
    """Past MAX_STORED, evict least-recently-seen; the newest write must survive."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    total = USER_DIRECTIVE_MAX_STORED + 10
    for i in range(total):
        # Increasing last_seen: t0 is oldest.
        mgr.record(name, locale="zh", kind="ban_topic", term=f"t{i:03d}", now=float(i))
    data = _read_file(tmp_path, name)
    stored = [e["term"] for e in data["directives"]]
    assert len(stored) == USER_DIRECTIVE_MAX_STORED
    # Keep newest, evict oldest.
    assert f"t{total - 1:03d}" in stored
    assert "t000" not in stored
    # Retain exactly the newest last_seen entries, matching get_active sorting.
    assert set(stored) == {
        f"t{i:03d}" for i in range(total - USER_DIRECTIVE_MAX_STORED, total)
    }


def test_refresh_branch_also_rotates(tmp_path):
    """An over-cap store must come back under cap even with no new terms."""
    # Existing files may have hundreds of entries from before caps. Users repeating only existing
    # instructions never enter insertion, so rotation on refresh is needed to shrink these files
    # to cap. Every record synchronously reads/writes the whole file on each user-message path.
    mgr = _build_manager(tmp_path)
    name = "Neko"
    over = USER_DIRECTIVE_MAX_STORED + 20
    for i in range(over):
        mgr.record(name, locale="zh", kind="ban_topic", term=f"t{i:03d}", now=float(i))
    # Inject over-cap cache state to simulate files already oversized before upgrade.
    mgr._cache[name] = [
        {"term": f"old{i:03d}", "kind": "ban_topic", "locale": "zh",
         "created_at": 0.0, "last_seen_at": float(i),
         "expire_at": 1e12, "hit_count": 1, "source": "regex"}
        for i in range(over)
    ]
    # Refresh one existing instruction without insertion.
    mgr.record(name, locale="zh", kind="ban_topic", term="old000", now=1e6)
    stored = _read_file(tmp_path, name)["directives"]
    assert len(stored) == USER_DIRECTIVE_MAX_STORED


def test_new_entry_rotated_out_immediately_is_not_reported_as_recorded(tmp_path):
    """record() must not claim success for a row rotate just evicted."""
    # Trigger: cap active entries all have last_seen >= this timestamp. Clock rollback
    # (NTP correction / resume / dual-boot timezone on this Windows desktop app) or same-millisecond
    # ties suffice. Stable sorting preserves ties, leaving newly appended entries at the tail where slicing
    # removes them. Unconditional success would make callers mark a nonexistent
    # term for prompt injection.
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr._cache[name] = [
        {"term": f"full{i:03d}", "kind": "ban_topic", "locale": "zh",
         "created_at": 0.0, "last_seen_at": 9000.0,
         "expire_at": 1e12, "hit_count": 1, "source": "regex"}
        for i in range(USER_DIRECTIVE_MAX_STORED)
    ]
    # Clock rollback makes the new timestamp older than every stored entry.
    result = mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=1000.0)
    stored = {e["term"] for e in _read_file(tmp_path, name)["directives"]}
    assert "加班" not in stored, "前提：这条确实被 rotate 挤掉了"
    assert result == {}, "被挤掉就不能报告成功，否则上游会去渲染一个不存在的 term"


def test_refreshed_entry_rotated_out_is_not_reported_as_recorded(tmp_path):
    """The refresh branch needs the same eviction guard as the insert branch."""
    # Symmetric bug: refresh rotation was added to fix preexisting oversized files,
    # without revisiting unconditional return dict(e); greptile P1 caught it.
    # Rollback makes refreshed last_seen oldest, so rotation evicts it,
    # but the caller marks a term absent from disk for injection.
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr._cache[name] = [
        {"term": "加班", "kind": "ban_topic", "locale": "zh", "created_at": 0.0,
         "last_seen_at": 9000.0, "expire_at": 1e12, "hit_count": 1, "source": "regex"}
    ] + [
        {"term": f"x{i:03d}", "kind": "ban_topic", "locale": "zh", "created_at": 0.0,
         "last_seen_at": 9000.0 + i + 1, "expire_at": 1e12, "hit_count": 1,
         "source": "regex"}
        for i in range(USER_DIRECTIVE_MAX_STORED)
    ]
    # Clock rollback: overtime refresh timestamp predates every stored entry.
    result = mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=1000.0)

    stored = {e["term"] for e in mgr._cache[name]}
    assert "加班" not in stored, "前提：这条确实被 rotate 挤掉了"
    assert result == {}, "被挤掉就不能报告成功，否则上游会去渲染一个不存在的 term"


def test_rotate_drops_expired_before_live_entries(tmp_path):
    """Expired rows go first — dead data must not evict a live directive."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    # Fill cap slots with already expired entries.
    for i in range(USER_DIRECTIVE_MAX_STORED):
        mgr.record(name, locale="zh", kind="ban_topic", term=f"old{i:03d}", now=float(i))
    # Advance beyond all expiries, then insert a new entry.
    fresh_at = USER_DIRECTIVE_TTL_SECONDS + 10_000.0
    mgr.record(name, locale="zh", kind="ban_topic", term="新话题", now=fresh_at)

    stored = {e["term"] for e in _read_file(tmp_path, name)["directives"]}
    assert "新话题" in stored
    # Remove the entire expired group, not just one entry to make room.
    assert not any(t.startswith("old") for t in stored)


def test_record_case_insensitive_dedup(tmp_path):
    """Case does not affect deduplication: Work and work merge."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="en", kind="ban_topic", term="Work", now=1000.0)
    mgr.record(name, locale="en", kind="ban_topic", term="work", now=2000.0)
    active = mgr.get_active(name, now=2000.0)
    assert len(active) == 1
    assert active[0]["hit_count"] == 2


def test_record_different_terms_keep_separate(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=1000.0)
    mgr.record(name, locale="zh", kind="ban_topic", term="股票", now=1001.0)
    active = mgr.get_active(name, now=1001.0)
    assert len(active) == 2
    assert {e["term"] for e in active} == {"加班", "股票"}


# ── 3. TTL ────────────────────────────────────────────────────────


def test_ttl_expires_after_window(tmp_path):
    """After three days, get_active excludes the entry."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=0.0)
    # Inside the boundary.
    assert mgr.get_active(name, now=USER_DIRECTIVE_TTL_SECONDS - 1)
    # Outside the boundary.
    assert mgr.get_active(name, now=USER_DIRECTIVE_TTL_SECONDS + 1) == []


def test_purge_expired_drops_entries(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=0.0)
    mgr.record(name, locale="zh", kind="ban_topic", term="股票", now=1000.0)
    # Advance to overtime expiry while stocks remains active.
    # Overtime expires at USER_DIRECTIVE_TTL_SECONDS; stocks at 1000 + USER_DIRECTIVE_TTL_SECONDS.
    purge_at = USER_DIRECTIVE_TTL_SECONDS + 500.0
    removed = mgr.purge_expired(name, now=purge_at)
    assert removed == 1
    data = _read_file(tmp_path, name)
    assert {e["term"] for e in data["directives"]} == {"股票"}


def test_get_active_sorted_by_last_seen(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    # Terms must have at least two characters, validated at record boundary (CodeRabbit Minor).
    mgr.record(name, locale="zh", kind="ban_topic", term="aa", now=100.0)
    mgr.record(name, locale="zh", kind="ban_topic", term="bbb", now=200.0)
    mgr.record(name, locale="zh", kind="ban_topic", term="cccc", now=150.0)
    active = mgr.get_active(name, now=200.0)
    assert [e["term"] for e in active] == ["bbb", "cccc", "aa"]


def test_record_rejects_invalid_term(tmp_path):
    """record() rejects whitespace / oversized / non-string terms at its boundary."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    # Whitespace.
    assert mgr.record(name, locale="zh", kind="ban_topic", term="") == {}
    assert mgr.record(name, locale="zh", kind="ban_topic", term="   ") == {}
    # Single character.
    assert mgr.record(name, locale="zh", kind="ban_topic", term="X") == {}
    # Too long (>40).
    assert mgr.record(name, locale="zh", kind="ban_topic", term="x" * 41) == {}
    # Non-string.
    assert mgr.record(name, locale="zh", kind="ban_topic", term=None) == {}  # type: ignore[arg-type]
    # Valid
    assert mgr.record(name, locale="zh", kind="ban_topic", term="OK")
    # Trim both ends before persistence.
    e = mgr.record(name, locale="zh", kind="ban_topic", term="  ban-me  ")
    assert e["term"] == "ban-me"


def test_get_active_respects_limit(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    for i in range(30):
        mgr.record(
            name, locale="zh", kind="ban_topic",
            term=f"term-{i:02d}", now=float(i),
        )
    active = mgr.get_active(name, now=100.0, limit=5)
    assert len(active) == 5
    # Take the five greatest last_seen values.
    assert [e["term"] for e in active] == [
        "term-29", "term-28", "term-27", "term-26", "term-25"
    ]


# -- 3b. Pending injection flags during sessions. --


def _arecord(mgr, name, term, **kwargs):
    import asyncio
    return asyncio.run(
        mgr.arecord(name, locale="zh", kind="ban_topic", term=term, source="llm", **kwargs)
    )


def test_arecord_marks_pending_injection(tmp_path, monkeypatch):
    """A stored directive raises the in-process flag main_logic consumes to inject."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    assert mgr.take_pending_injection(name) is False  # Initially clean.
    # Said and written before this manager existed, so the file check cannot
    # report it: only the in-process flag can make the next take True.
    monkeypatch.setattr("memory.user_directives._now", lambda: mgr._injection_origin - 60)
    stored = _arecord(mgr, name, "小明")
    monkeypatch.undo()
    assert stored
    assert mgr.take_pending_injection(name) is True
    assert mgr.take_pending_injection(name) is False


def test_take_pending_injection_is_take_once(tmp_path):
    """The flag is consumed once; otherwise every later turn re-injects it."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    _arecord(mgr, name, "小明")
    assert mgr.take_pending_injection(name) is True
    assert mgr.take_pending_injection(name) is False


def test_out_of_range_term_leaves_no_pending_flag(tmp_path):
    """A term rejected by the length check must not leave an empty-injection flag."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    # record rejects at boundary validation and returns {}.
    assert mgr.record(name, locale="zh", kind="ban_topic", term="x") == {}
    assert mgr.take_pending_injection(name) is False


def test_pending_flag_is_per_character(tmp_path):
    mgr = _build_manager(tmp_path)
    _arecord(mgr, "Neko", "小明")
    assert mgr.take_pending_injection("Other") is False
    assert mgr.take_pending_injection("Neko") is True


def test_clear_drops_pending_flag(tmp_path):
    """After clear there is nothing to inject, so the flag must go too."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    _arecord(mgr, name, "小明")
    mgr.clear(name)
    assert mgr.take_pending_injection(name) is False


# -- 3c. Another process wrote the file (memory server / memory browser). --


def test_entry_written_by_another_process_is_pending_once(tmp_path):
    """The reader never saw the write happen; the file alone has to tell it."""
    import time

    reader = _build_manager(tmp_path)  # main server
    writer = _build_manager(tmp_path)  # memory server
    name = "Neko"
    assert reader.take_pending_injection(name) is False
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm",
                  now=time.time() + 1)
    assert reader.take_pending_injection(name) is True
    # Take-once: the same entry does not re-inject on every later turn.
    assert reader.take_pending_injection(name) is False
    assert reader.take_pending_injection(name) is False


def test_cross_process_repeat_is_pending_again(tmp_path):
    """Saying it again refreshes last_seen_at, and that is news, as in-process."""
    import time

    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    t0 = time.time() + 1
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm", now=t0)
    assert reader.take_pending_injection(name) is True
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm", now=t0 + 5)
    assert reader.take_pending_injection(name) is True
    assert reader.take_pending_injection(name) is False


def test_entries_older_than_the_reader_are_not_pending(tmp_path, monkeypatch):
    """What was on disk before this process started is already in its session prompts."""
    import time

    clock = {"now": time.time() - 60}
    monkeypatch.setattr("memory.user_directives._now", lambda: clock["now"])
    writer = _build_manager(tmp_path)
    name = "Neko"
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="manual")
    clock["now"] += 60
    reader = _build_manager(tmp_path)
    assert reader.take_pending_injection(name) is False


def _pin_store_clock(monkeypatch, value: float) -> None:
    """Pin the wall clock the directive store reads, for that module only."""
    import importlib

    from tests.fake_clock import patch_module_clock

    patch_module_clock(
        monkeypatch, importlib.import_module("memory.user_directives"), time=lambda: value,
    )


def test_same_mtime_size_and_inode_still_reloads(tmp_path, monkeypatch):
    """The reader sees exactly the same (mtime_ns, size, inode) twice, yet the
    content changed (coarse timestamps, reused inode). A read taken that close
    to the file's mtime must not be trusted. Clocks are pinned: the file's
    mtime is T and the reader reads at T + 1 s, inside the 2 s window, however
    slow the machine running the test is."""
    import os

    t = 1_800_000_000
    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm", now=1000.0)
    path = os.path.join(str(tmp_path), name, "user_directives.json")
    os.utime(path, ns=(t * 10**9, t * 10**9))
    _pin_store_clock(monkeypatch, t + 1.0)
    assert reader.get_active_terms(name, now=1001.0) == ["考研"]
    before = os.stat(path)
    # Same-length content, rewritten in place (same inode), mtime put back.
    text = _read_text(path).replace("考研", "加班")
    with open(path, "r+", encoding="utf-8") as f:
        f.write(text)
        f.truncate()
    os.utime(path, ns=(t * 10**9, t * 10**9))
    after = os.stat(path)
    assert (after.st_mtime_ns, after.st_size, after.st_ino) == (
        before.st_mtime_ns, before.st_size, before.st_ino,
    )
    assert reader.get_active_terms(name, now=1001.0) == ["加班"]


def test_a_settled_file_is_served_from_the_cache(tmp_path, monkeypatch):
    """Control: read well after the mtime, the cache is trusted again."""
    import os

    t = 1_800_000_000
    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm", now=1000.0)
    path = os.path.join(str(tmp_path), name, "user_directives.json")
    os.utime(path, ns=(t * 10**9, t * 10**9))
    _pin_store_clock(monkeypatch, t + 10.0)
    assert reader.get_active_terms(name, now=1001.0) == ["考研"]
    text = _read_text(path).replace("考研", "加班")
    with open(path, "r+", encoding="utf-8") as f:
        f.write(text)
        f.truncate()
    os.utime(path, ns=(t * 10**9, t * 10**9))
    assert reader.get_active_terms(name, now=1001.0) == ["考研"]


def test_clear_after_a_writer_restart_keeps_the_write_mark(tmp_path, monkeypatch):
    frozen = 1_800_000_000.0
    monkeypatch.setattr("memory.user_directives._now", lambda: frozen)
    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm")
    assert reader.take_pending_injection(name, now=frozen) is True
    restarted = _build_manager(tmp_path)
    restarted.clear(name)
    restarted.record(name, locale="zh", kind="ban_topic", term="加班", source="llm")
    assert reader.take_pending_injection(name, now=frozen) is True


def test_a_late_expired_record_never_evicts_a_live_one(tmp_path):
    """At the cap, a replayed turn whose lifetime already ended must not push
    out a directive that is still alive."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    now = 10_000_000.0
    for i in range(USER_DIRECTIVE_MAX_STORED):
        mgr.record(name, locale="zh", kind="ban_topic", term=f"t{i:03d}", now=now + i)
    long_ago = now - USER_DIRECTIVE_TTL_MAX_SECONDS * 2
    mgr.record(name, locale="zh", kind="ban_topic", term="late", now=now + 500, said_at=long_ago)
    terms = {e["term"] for e in mgr.get_active(name, now=now + 501, limit=0)}
    assert "late" not in terms
    assert len(terms) == USER_DIRECTIVE_MAX_STORED
    assert "t000" in terms


def test_a_removed_latest_entry_never_lends_its_stamp(tmp_path, monkeypatch):
    """Remove the newest entry, then write again in the same clock tick: the new
    write must still read as new to a reader that already saw the removed one."""
    frozen = 1_800_000_000.0
    monkeypatch.setattr("memory.user_directives._now", lambda: frozen)
    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm")
    assert reader.take_pending_injection(name, now=frozen) is True
    writer.remove(name, "考研")
    writer.record(name, locale="zh", kind="ban_topic", term="加班", source="llm")
    assert reader.take_pending_injection(name, now=frozen) is True
    # And across a writer restart (the mark is in the file).
    writer2 = _build_manager(tmp_path)
    writer2.remove(name, "加班")
    writer2.record(name, locale="zh", kind="ban_topic", term="股票", source="llm")
    assert reader.take_pending_injection(name, now=frozen) is True


def test_a_coarse_clock_never_hides_a_write(tmp_path, monkeypatch):
    """Windows' clock ticks about every 15.6 ms: a write can share the reader's
    start stamp, and two writes can share one tick. Neither may be missed."""
    frozen = 1_800_000_000.0
    monkeypatch.setattr("memory.user_directives._now", lambda: frozen)
    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm")
    assert reader.take_pending_injection(name, now=frozen) is True
    writer.record(name, locale="zh", kind="ban_topic", term="加班", source="llm")
    assert reader.take_pending_injection(name, now=frozen) is True
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm")
    assert reader.take_pending_injection(name, now=frozen) is True
    assert reader.take_pending_injection(name, now=frozen) is False


def test_removal_by_another_process_is_not_pending(tmp_path):
    """Nothing new to add when a ban goes away."""
    import time

    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    t0 = time.time() + 1
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm", now=t0)
    writer.record(name, locale="zh", kind="ban_topic", term="加班", source="llm", now=t0 + 1)
    assert reader.take_pending_injection(name) is True
    removed = writer.remove(name, "加班")
    assert removed is True
    assert reader.take_pending_injection(name) is False


def test_expired_entry_from_another_process_is_not_pending(tmp_path):
    import time

    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm",
                  now=time.time() + 1)
    far_future = time.time() + USER_DIRECTIVE_TTL_MAX_SECONDS * 2
    assert reader.take_pending_injection(name, now=far_future) is False


def test_atake_pending_injection_runs_off_the_event_loop(tmp_path, monkeypatch):
    import asyncio
    import threading
    import time

    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    writer.record("Neko", locale="zh", kind="ban_topic", term="考研", source="llm",
                  now=time.time() + 1)
    seen_threads = []
    real = reader.take_pending_injection

    def _spy(name, **kwargs):
        seen_threads.append(threading.current_thread())
        return real(name, **kwargs)

    monkeypatch.setattr(reader, "take_pending_injection", _spy)
    assert asyncio.run(reader.atake_pending_injection("Neko")) is True
    assert seen_threads and seen_threads[0] is not threading.main_thread()


# ── 4. prompt render ─────────────────────────────────────────────


@pytest.mark.parametrize("lang,header_substring", [
    ("zh", "用户最近"),
    ("en", "user recently"),
    ("ja", "ユーザー"),
    ("ko", "사용자"),
    ("ru", "пользователь"),
    ("es", "usuario"),
    ("pt", "usuário"),
])
def test_render_prompt_block_per_lang(lang, header_substring):
    text = render_directives_block(["加班", "股票"], lang)
    assert "加班" in text and "股票" in text
    assert header_substring.lower() in text.lower()


def test_render_prompt_block_empty_returns_empty_string():
    assert render_directives_block([], "zh") == ""


def test_manager_render_prompt_block_integration(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    # Return "" when empty.
    assert mgr.render_prompt_block(name, "zh") == ""
    # Active entries form a complete block.
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=1000.0)
    block = mgr.render_prompt_block(name, "zh", now=1000.0)
    assert "加班" in block
    assert block.startswith("\n")  # Leading newline facilitates concatenation.


def test_manager_render_skips_expired(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=0.0)
    block = mgr.render_prompt_block(
        name, "zh", now=USER_DIRECTIVE_TTL_SECONDS + 1
    )
    assert block == ""


# -- 5. Persistence roundtrip. --


def test_load_round_trip_from_disk(tmp_path):
    """Record, rebuild the manager, and load: fields remain identical."""
    name = "Neko"
    mgr1 = _build_manager(tmp_path)
    mgr1.record(name, locale="zh", kind="ban_topic", term="加班", now=1000.0)
    mgr1.record(name, locale="en", kind="ban_topic", term="work", now=1500.0)

    mgr2 = _build_manager(tmp_path)
    active = mgr2.get_active(name, now=2000.0)
    terms = sorted(e["term"] for e in active)
    assert terms == ["work", "加班"]


def test_corrupt_file_starts_empty(tmp_path):
    """Externally corrupt files restart empty after reconstruction, nonfatally."""
    name = "Neko"
    char_dir = os.path.join(str(tmp_path), name)
    os.makedirs(char_dir, exist_ok=True)
    with open(os.path.join(char_dir, "user_directives.json"), "w", encoding="utf-8") as f:
        f.write("this is not json {")
    mgr = _build_manager(tmp_path)
    assert mgr.get_active(name, now=1000.0) == []


# ── 6. clear ─────────────────────────────────────────────────────


def test_clear_removes_all(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=1000.0)
    mgr.clear(name)
    assert mgr.get_active(name, now=1000.0) == []
    data = _read_file(tmp_path, name)
    assert data["directives"] == []


# ── 8. schema-2 migration: rule-extracted entries go, once ──────────


@pytest.fixture
def writer_process(monkeypatch):
    """Behave as the memory server, the one process that rewrites old files."""
    monkeypatch.setattr("memory.user_directives._ON_DISK_MIGRATION", True)


def _read_text(path) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write_raw(tmp_path, name, payload) -> str:
    char_dir = os.path.join(str(tmp_path), name)
    os.makedirs(char_dir, exist_ok=True)
    path = os.path.join(char_dir, "user_directives.json")
    with open(path, "w", encoding="utf-8") as f:
        if isinstance(payload, str):
            f.write(payload)
        else:
            json.dump(payload, f, ensure_ascii=False)
    return path


def _entry(term, source, *, last_seen=1000.0):
    row = {
        "term": term, "kind": "ban_topic", "locale": "zh",
        "created_at": last_seen, "last_seen_at": last_seen,
        "expire_at": last_seen + USER_DIRECTIVE_TTL_SECONDS, "hit_count": 1,
    }
    if source is not None:
        row["source"] = source
    return row


def test_migration_keeps_only_manual_and_model_entries(tmp_path, writer_process):
    """A version-1 file loses what the regex wrote; manual (and llm) entries stay."""
    name = "Neko"
    _write_raw(tmp_path, name, {"version": 1, "directives": [
        _entry("哈哈", "regex"),
        _entry("了 再说钓鱼也要有kpi", "regex"),
        _entry("mc", "manual"),
        _entry("考研", "llm"),
        # No source field at all predates the field: always the regex extractor.
        _entry("工作了 现在只想眯会儿", None),
    ]})
    mgr = _build_manager(tmp_path)
    assert sorted(mgr.get_active_terms(name, now=1001.0)) == ["mc", "考研"]
    data = _read_file(tmp_path, name)
    assert data["version"] == 2
    assert sorted(e["term"] for e in data["directives"]) == ["mc", "考研"]
    assert {e["source"] for e in data["directives"]} == {"manual", "llm"}


def test_migration_runs_once(tmp_path, writer_process):
    """The version written back is the marker: a later read never filters again."""
    name = "Neko"
    path = _write_raw(tmp_path, name, {"version": 1, "directives": [
        _entry("哈哈", "regex"), _entry("mc", "manual"),
    ]})
    mgr = _build_manager(tmp_path)
    assert mgr.get_active_terms(name, now=1001.0) == ["mc"]
    first = _read_text(path)
    mtime = os.stat(path).st_mtime_ns

    # Fresh process, same file: nothing rewritten.
    mgr2 = _build_manager(tmp_path)
    assert mgr2.get_active_terms(name, now=1001.0) == ["mc"]
    assert _read_text(path) == first
    assert os.stat(path).st_mtime_ns == mtime

    # A version-2 file is never filtered, even if a "regex" row shows up in it.
    _write_raw(tmp_path, name, {"version": 2, "directives": [
        _entry("legacy", "regex"), _entry("mc", "manual"),
    ]})
    mgr3 = _build_manager(tmp_path)
    assert sorted(mgr3.get_active_terms(name, now=1001.0)) == ["legacy", "mc"]


def test_migration_on_a_file_with_nothing_to_drop_still_marks_it(tmp_path, writer_process):
    name = "Neko"
    _write_raw(tmp_path, name, {"directives": [_entry("mc", "manual")]})
    mgr = _build_manager(tmp_path)
    assert mgr.get_active_terms(name, now=1001.0) == ["mc"]
    assert _read_file(tmp_path, name)["version"] == 2


def test_migration_without_a_file_creates_nothing(tmp_path, writer_process):
    mgr = _build_manager(tmp_path)
    assert mgr.get_active_terms("Neko", now=1001.0) == []
    assert not os.path.exists(os.path.join(str(tmp_path), "Neko"))


@pytest.mark.parametrize("payload", [
    "this is not json {",
    "[1, 2, 3]",
    json.dumps({"version": 1, "directives": "nope"}),
    json.dumps({"version": "x", "directives": [None, 3, {"term": 5}]}),
])
def test_migration_survives_damaged_files(tmp_path, writer_process, payload):
    name = "Neko"
    _write_raw(tmp_path, name, payload)
    mgr = _build_manager(tmp_path)
    assert mgr.get_active_terms(name, now=1001.0) == []
    # And the store still works afterwards.
    stored = mgr.record(name, locale="zh", kind="ban_topic", term="加班", now=1002.0)
    assert stored
    assert mgr.get_active_terms(name, now=1003.0) == ["加班"]


def test_migration_is_not_reported_as_a_new_directive(tmp_path, writer_process):
    """Rewriting the file during migration must not arm a mid-session injection."""
    import time

    name = "Neko"
    _write_raw(tmp_path, name, {"version": 1, "directives": [
        _entry("哈哈", "regex", last_seen=time.time() - 60),
        _entry("mc", "manual", last_seen=time.time() - 60),
    ]})
    mgr = _build_manager(tmp_path)
    assert mgr.take_pending_injection(name) is False
    assert mgr.get_active_terms(name) == ["mc"]


def test_migration_under_write_fence_filters_in_memory_and_retries_later(
    tmp_path, monkeypatch, writer_process,
):
    import utils.character_memory as cm_module

    name = "Neko"
    path = _write_raw(tmp_path, name, {"version": 1, "directives": [
        _entry("哈哈", "regex"), _entry("mc", "manual"),
    ]})
    real_fence = cm_module.is_character_write_fenced
    monkeypatch.setattr(cm_module, "is_character_write_fenced", lambda n: n == name)
    mgr = _build_manager(tmp_path)
    assert mgr.get_active_terms(name, now=1001.0) == ["mc"]
    with open(path, encoding="utf-8") as f:
        assert json.load(f)["version"] == 1

    monkeypatch.setattr(cm_module, "is_character_write_fenced", real_fence)
    mgr2 = _build_manager(tmp_path)
    assert mgr2.get_active_terms(name, now=1001.0) == ["mc"]
    assert _read_file(tmp_path, name)["version"] == 2


def test_an_older_turn_written_later_is_still_reported(tmp_path):
    """Confirmations can finish out of order: B (newer turn) lands first, then
    A (older turn). The reader must still report A, and A must not shorten B."""
    import time

    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    t = time.time()
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm", now=t - 5)
    assert reader.take_pending_injection(name) is True
    writer.record(name, locale="zh", kind="ban_topic", term="加班", source="llm", now=t - 30)
    assert reader.take_pending_injection(name) is True


def test_an_older_repeat_never_moves_a_directive_backwards(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=2000.0)
    before = mgr.get_active(name, now=2001.0)[0]
    mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=1000.0)
    after = mgr.get_active(name, now=2001.0)[0]
    assert after["last_seen_at"] == before["last_seen_at"] == 2000.0
    assert after["expire_at"] >= before["expire_at"]
    assert after["hit_count"] == 2


def test_renewal_counts_from_the_newest_mention_in_any_order(tmp_path):
    """Two mentions confirmed newest-first: the renewal is still counted from
    the newest one, not from the older one that arrived last."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=2000.0, said_at=2000.0)
    mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=2001.0, said_at=1000.0)
    entry = mgr.get_active(name, now=2002.0)[0]
    assert entry["last_seen_at"] == 2000.0
    assert entry["expire_at"] == 2000.0 + _effective_ttl(2)


def test_clear_also_blocks_in_flight_writes(tmp_path):
    """A request started before a clear is not written back; one started after
    is. Counter-based, so a coarse clock (Windows) cannot tie the two."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="考研")
    started = mgr.removal_mark()
    mgr.clear(name)
    assert mgr.record(
        name, locale="zh", kind="ban_topic", term="加班", unless_removed_since=started,
    ) == {}
    # A request that started after the clear (no clock involved) is unaffected.
    later = mgr.removal_mark()
    assert mgr.record(name, locale="zh", kind="ban_topic", term="加班", unless_removed_since=later)


def test_a_removal_blocks_only_its_own_term(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="考研")
    started = mgr.removal_mark()
    mgr.remove(name, "考研")
    assert mgr.record(name, locale="zh", kind="ban_topic", term="考研", unless_removed_since=started) == {}
    assert mgr.record(name, locale="zh", kind="ban_topic", term="加班", unless_removed_since=started)


def test_clock_rollback_never_hides_a_write(tmp_path, monkeypatch):
    """#4511 item 5: a clock moved back by an hour, then a writer restart. The
    persisted write_mark keeps written_at increasing, so nothing is missed."""
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr("memory.user_directives._now", lambda: clock["t"])
    reader = _build_manager(tmp_path)
    writer = _build_manager(tmp_path)
    name = "Neko"
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm")
    assert reader.take_pending_injection(name, now=clock["t"]) is True
    clock["t"] -= 3600
    writer.record(name, locale="zh", kind="ban_topic", term="加班", source="llm")
    assert reader.take_pending_injection(name, now=clock["t"]) is True
    clock["t"] -= 3600
    restarted = _build_manager(tmp_path)
    restarted.record(name, locale="zh", kind="ban_topic", term="股票", source="llm")
    assert reader.take_pending_injection(name, now=clock["t"]) is True


def test_a_pending_turn_is_still_recognized_after_many_later_hits(tmp_path):
    """An unfinished operation can be replayed after many later turns hit the
    same term; its id must still be remembered then."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=1000.0, turn_id="op-old")
    for i in range(20):
        mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=1001.0 + i, turn_id=f"op-{i}")
    hits = mgr.get_active(name, now=1100.0)[0]["hit_count"]
    reloaded = _build_manager(tmp_path)
    reloaded.record(name, locale="zh", kind="ban_topic", term="考研", now=1100.0, turn_id="op-old")
    assert reloaded.get_active(name, now=1101.0)[0]["hit_count"] == hits


def test_a_failed_save_leaves_no_trace_in_the_cache(tmp_path, monkeypatch):
    """If the write fails, the entry and its turn id must not linger in the
    cache: a retry of the same turn has to be able to write it."""
    from memory.user_directives import _SAVE_FAILED

    mgr = _build_manager(tmp_path)
    name = "Neko"
    monkeypatch.setattr(mgr, "_save_unlocked", lambda n, raise_on_error=False: _SAVE_FAILED)
    assert mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=1000.0, turn_id="op-1") == {}
    assert mgr.get_active_terms(name, now=1001.0) == []
    monkeypatch.undo()
    stored = mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=1000.0, turn_id="op-1")
    assert stored and stored["hit_count"] == 1


def test_a_duplicate_turn_is_reported_as_not_written(tmp_path):
    import asyncio

    mgr = _build_manager(tmp_path)
    name = "Neko"
    first = asyncio.run(mgr.arecord(name, locale="zh", kind="ban_topic", term="考研", turn_id="op-1"))
    assert first
    assert mgr.take_pending_injection(name) is True
    again = asyncio.run(mgr.arecord(name, locale="zh", kind="ban_topic", term="考研", turn_id="op-1"))
    assert again == {}
    # No new pending flag from the duplicate.
    assert mgr.take_pending_injection(name) is False


def test_turn_ids_survive_a_reload(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=1000.0, turn_id="op-1")
    reloaded = _build_manager(tmp_path)
    reloaded.record(name, locale="zh", kind="ban_topic", term="考研", now=1001.0, turn_id="op-1")
    assert reloaded.get_active(name, now=1002.0)[0]["hit_count"] == 1


def test_reader_process_filters_but_never_rewrites(tmp_path, monkeypatch):
    """The main server must not write: its stale snapshot could overwrite a
    directive the memory server stored in between (no cross-process lock)."""
    # Process-wide flag: set explicitly, whatever earlier tests left behind.
    monkeypatch.setattr("memory.user_directives._ON_DISK_MIGRATION", False)
    name = "Neko"
    path = _write_raw(tmp_path, name, {"version": 1, "directives": [
        _entry("哈哈", "regex"), _entry("mc", "manual"),
    ]})
    before = _read_text(path)
    reader = _build_manager(tmp_path)
    assert reader.get_active_terms(name, now=1001.0) == ["mc"]
    assert _read_text(path) == before

    # The memory server then stores a new term (and migrates); the reader
    # reloads on the file change and sees it, without the regex entry.
    monkeypatch.setattr("memory.user_directives._ON_DISK_MIGRATION", True)
    writer = _build_manager(tmp_path)
    writer.record(name, locale="zh", kind="ban_topic", term="考研", source="llm", now=1002.0)
    monkeypatch.setattr("memory.user_directives._ON_DISK_MIGRATION", False)
    assert sorted(reader.get_active_terms(name, now=1003.0)) == ["mc", "考研"]
    assert _read_file(tmp_path, name)["version"] == 2


def test_manual_add_of_an_extracted_term_relabels_it(tmp_path):
    """A term the user typed in by hand is theirs, whoever stored it first."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", source="llm", now=1000.0)
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", source="manual", now=1001.0)
    assert [e["source"] for e in mgr.get_active(name, now=1002.0)] == ["manual"]
    # A later model hit never downgrades it.
    mgr.record(name, locale="zh", kind="ban_topic", term="加班", source="llm", now=1003.0)
    assert [e["source"] for e in mgr.get_active(name, now=1004.0)] == ["manual"]


# ── 9. find_directive_term_hits: one rule for every hard consumer ────


@pytest.mark.parametrize("terms,text,expected", [
    (["加班"], "今天又加班到很晚吧？", ["加班"]),
    (["Work"], "How was WORK today?", ["Work"]),
    (["work"], "今天work怎么样", ["work"]),
    (["it"], "My favorite part was waiting.", []),
    (["这个", "加班"], "这个周末还要加班吗？", ["加班"]),
    (["me"], "Hey, let me know how it went!", []),
    (["US"], "Want us to pick a movie?", []),
    (["US"], "The US economy is wild.", ["US"]),
    (["遊戲"], "这个游戏真好玩", ["遊戲"]),
    # Width folded on both sides, comparison only (#4511 item 2).
    (["ＰＳ５"], "Want to play PS5 tonight?", ["ＰＳ５"]),
    (["PS5"], "今晚玩ＰＳ５吗", ["PS5"]),
    (["ｶﾀｶﾅ"], "カタカナの練習", ["ｶﾀｶﾅ"]),
    # Same normalization order on both sides (Kangxi radical 車 in the text).
    (["车站"], "去\u2f9e站接你", ["车站"]),
    # Full-width referents and pronoun-shaped names keep their special rules.
    (["ｔｈｉｓ"], "this is it", []),
    (["ｍｅ"], "call me later", []),
    (["ＵＳ"], "tell us about it", []),
    (["ＵＳ"], "The US economy", ["ＵＳ"]),
    (["Ｈｅｒ"], "her book", []),
    # Whitespace between Han characters is ignored on both sides (ASR).
    (["工 作"], "今天工作累吗", ["工 作"]),
    (["工作"], "今天 工 作 累吗", ["工作"]),
    # English plural of the last word still counts, nothing longer does.
    (["horror movie"], "Horror movies tonight?", ["horror movie"]),
    (["box"], "Two boxes arrived", ["box"]),
    (["car"], "Two cars outside", ["car"]),
    (["car"], "Nobody cares", []),
    (["potato"], "Mashed potatoes", ["potato"]),
    (["cat"], "That catalog is long", []),
    ([], "anything", []),
    (["加班"], "", []),
])
def test_find_directive_term_hits(terms, text, expected):
    from memory.user_directives import find_directive_term_hits

    assert find_directive_term_hits(text, terms) == expected


def test_full_and_half_width_forms_are_one_entry(tmp_path):
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="ＰＳ５", now=1000.0)
    stored = mgr.record(name, locale="zh", kind="ban_topic", term="ps5", now=1001.0)
    assert stored["hit_count"] == 2
    assert len(mgr.get_active(name, now=1002.0)) == 1
    # Removing either spelling removes the entry and blocks in-flight writes
    # of the other spelling.
    mark = mgr.removal_mark()
    removed = mgr.remove(name, "PS5")
    assert removed is True
    assert mgr.get_active(name, now=1003.0) == []
    assert mgr.record(
        name, locale="zh", kind="ban_topic", term="ＰＳ５", now=1004.0,
        unless_removed_since=mark,
    ) == {}


def test_failed_save_on_remove_and_clear_is_not_reported_as_done(tmp_path, monkeypatch):
    from memory.user_directives import _SAVE_FAILED

    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=1000.0)
    monkeypatch.setattr(mgr, "_save_unlocked", lambda n, raise_on_error=False: _SAVE_FAILED)
    removed = mgr.remove(name, "考研")
    assert removed is False
    assert mgr.get_active_terms(name, now=1001.0) == ["考研"]
    mgr.clear(name)
    monkeypatch.undo()
    # The file was never cleared, so the entry is still there after the failure.
    assert mgr.get_active_terms(name, now=1002.0) == ["考研"]


def test_an_old_file_with_both_widths_merges_on_the_next_write(tmp_path):
    """Files from before the width-folded key can hold both spellings."""
    mgr = _build_manager(tmp_path)
    name = "Neko"
    mgr.record(name, locale="zh", kind="ban_topic", term="考研", now=1000.0)
    path = tmp_path / name / "user_directives.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    base = dict(data["directives"][0])
    data["directives"] = [
        {**base, "term": "ＰＳ５", "hit_count": 1, "created_at": 900.0,
         "last_seen_at": 900.0, "expire_at": 5000.0, "turn_ids": ["op-a"]},
        {**base, "term": "ps5", "hit_count": 5, "created_at": 950.0,
         "last_seen_at": 990.0, "expire_at": 9000.0, "turn_ids": ["op-b"]},
    ]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    fresh = _build_manager(tmp_path)
    stored = fresh.record(name, locale="zh", kind="ban_topic", term="ps5", now=1000.0, turn_id="op-c")
    assert stored["term"] == "ＰＳ５"
    assert stored["hit_count"] == 7
    assert stored["created_at"] == 900.0
    assert stored["expire_at"] >= 9000.0
    assert stored["turn_ids"] == ["op-a", "op-b", "op-c"]
    assert len(fresh.get_active(name, now=1001.0)) == 1
    # A replay of a turn counted under the other spelling is still a duplicate.
    again = fresh.record(name, locale="zh", kind="ban_topic", term="ＰＳ５", now=1002.0, turn_id="op-b")
    assert again == {}
