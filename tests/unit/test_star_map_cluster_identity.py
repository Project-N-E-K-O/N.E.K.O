# -*- coding: utf-8 -*-
"""Star Map cluster names and pictures stay with the cluster they were made for.

Covers: names surviving new memories, one-to-one matching when clusters split
or merge, the legacy cache layout, the background run naming only clusters that
have no name yet, reply parsing (title plus motif, or a bare title), and the
motif id list agreeing with the frontend sticker registry.
"""
from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

NAME = "星团猫"
CACHE = "star_map_clusters_cache.json"
T0 = datetime(2026, 12, 1, 12, 0)
REPO_ROOT = Path(__file__).resolve().parents[2]


def _fact(topic: int, index: int) -> dict:
    """One embedded fact; every topic owns an axis, so each topic is one cluster."""
    vec = np.zeros(16, dtype=np.float16)
    vec[topic] = 1.0
    vec[15] = 0.01 * (index % 10)
    return {
        "id": f"t{topic}_{index}",
        "entity": "master",
        "text": f"topic {topic} note {index}",
        "importance": 5,
        "embedding": base64.b64encode(vec.tobytes()).decode("ascii"),
    }


def _topics(**sizes: int) -> list[dict]:
    return [_fact(int(key[1:]), i) for key, size in sizes.items() for i in range(size)]


def _uids(topic: int, *indexes: int) -> list[str]:
    return [f"fact:master:t{topic}_{i}" for i in indexes]


class _Host:
    """One character directory plus a scripted summary model."""

    def __init__(self, root: Path):
        self.cm = MagicMock()
        self.cm.memory_dir = str(root)
        self.cm.aget_model_api_config = AsyncMock(
            return_value={"model": "m", "base_url": "http://192.0.2.1", "api_key": "k"},
        )
        self.root = root
        self.char_dir = root / NAME
        self.char_dir.mkdir(parents=True)
        self.prompts: list[str] = []

    def save_facts(self, facts: list[dict]) -> None:
        (self.char_dir / "facts.json").write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")

    def save_cache(self, payload: dict) -> None:
        (self.char_dir / CACHE).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def cache(self) -> dict:
        return json.loads((self.char_dir / CACHE).read_text(encoding="utf-8"))

    def build(self) -> dict:
        from memory.analytics.star_map import build_star_map

        return build_star_map(NAME, memory_dir=self.root)

    async def label(
        self, reply: dict, *, force: bool, now: datetime = T0, language: str = "zh-CN", meanwhile=None, commit=None,
    ) -> dict:
        """``meanwhile`` runs while the model call is in flight."""
        from memory.analytics import star_map

        async def _ainvoke(prompt):
            self.prompts.append(prompt)
            if meanwhile is not None:
                await meanwhile()
            return MagicMock(content=json.dumps(reply, ensure_ascii=False))

        llm = MagicMock(ainvoke=AsyncMock(side_effect=_ainvoke), aclose=AsyncMock())
        with (
            patch.object(star_map, "assert_cloudsave_writable"),
            patch.object(star_map, "create_chat_llm_async", AsyncMock(return_value=llm)),
        ):
            return await star_map.alabel_star_map_clusters(
                NAME, language=language, config_manager=self.cm, force=force, now=now, commit=commit,
            )


@pytest.fixture
def host(tmp_path):
    return _Host(tmp_path)


def _by_topic(star_map: dict) -> dict[int, dict]:
    """Clusters keyed by the topic of their medoid, independent of cluster ids."""
    return {int(re.search(r":t(\d+)_", c["medoid_uid"]).group(1)): c for c in star_map["clusters"]}


NAMED = {
    "0": {"title": "咖啡日常", "motif": "cat-teacup"},
    "1": {"title": "电影之夜", "motif": "cloud-moon"},
}


@pytest.mark.asyncio
async def test_names_survive_a_new_memory(host):
    host.save_facts(_topics(t0=9, t1=8))
    await host.label({"0": "咖啡日常", "1": "电影之夜"}, force=True)

    # Two more movie notes: the fingerprint changes and the clusters swap ranks.
    host.save_facts(_topics(t0=9, t1=10))
    after = host.build()
    clusters = _by_topic(after)
    assert clusters[1]["id"] == 0
    assert (clusters[0]["label"], clusters[1]["label"]) == ("咖啡日常", "电影之夜")
    assert after["labels_source"] == "llm_cached"


@pytest.mark.asyncio
async def test_motifs_follow_their_cluster_and_a_new_cluster_has_neither(host):
    host.save_facts(_topics(t0=9, t1=8))
    await host.label(NAMED, force=True)
    host.save_facts(_topics(t0=9, t1=10, t2=3))
    star_map = host.build()
    clusters = _by_topic(star_map)
    assert {t: (c["label"], c["motif"], c["label_source"]) for t, c in clusters.items()} == {
        0: ("咖啡日常", "cat-teacup", "llm"),
        1: ("电影之夜", "cloud-moon", "llm"),
        2: (clusters[2]["fallback_label"], None, "medoid"),
    }
    assert star_map["labels_source"] == "llm_cached"


def test_without_a_cache_every_label_is_the_medoid_text(host):
    host.save_facts(_topics(t0=9, t1=8))
    star_map = host.build()
    assert star_map["labels_source"] == "medoid"
    assert all(
        (c["label"], c["motif"], c["label_source"]) == (c["fallback_label"], None, "medoid")
        for c in star_map["clusters"]
    )


def _entry(label: str, motif: str | None, uids: list[str]) -> dict:
    return {"label": label, "motif": motif, "member_uids": uids, "scoped_uids": []}


def test_split_and_merged_clusters_never_share_a_name():
    from memory.analytics.star_map import _match_cached_clusters

    def names(entries, members):
        live = {uid for uids in members.values() for uid in uids}
        matched = _match_cached_clusters({"version": 2, "clusters": entries}, members, live, "other")
        return {cid: entry["label"] for cid, entry in matched.items()}

    coffee = _entry("咖啡", "cat-teacup", _uids(0, 0, 1, 2, 3))
    tea = _entry("茶", None, _uids(0, 4, 5, 6, 7))
    # An even split overlaps the cached cluster by half on both sides.
    assert names([coffee], {0: _uids(0, 0, 1), 1: _uids(0, 2, 3)}) == {0: "咖啡"}
    # An even merge overlaps both cached clusters by half.
    assert names([coffee, tea], {0: _uids(0, *range(8))}) == {0: "咖啡"}
    # The closer pair wins even when the other one comes first.
    assert names([coffee], {0: _uids(0, 0, 1), 1: _uids(0, 1, 2, 3)}) == {1: "咖啡"}
    # Below half the cluster is a different one.
    assert names([coffee], {0: _uids(0, 3, 4, 5, 6)}) == {}


def test_malformed_cache_entries_are_ignored():
    from memory.analytics.star_map import _match_cached_clusters

    uids = _uids(0, 0, 1)
    cache = {"clusters": [
        None, {"label": "", "member_uids": uids}, {"label": "x"}, {"label": "y", "member_uids": []},
        _entry("咖啡", "no-such-sticker", uids),
    ]}
    assert _match_cached_clusters(cache, {0: uids}, set(uids), "") == {0: _entry("咖啡", None, uids)}


@pytest.mark.asyncio
async def test_legacy_cache_is_read_by_hash_and_rewritten_on_the_next_naming(host):
    host.save_facts(_topics(t0=9, t1=8))
    legacy = {
        "corpus_hash": host.build()["corpus_hash"],
        "generated_at": T0.isoformat(),
        "language": "zh",
        "labels": {"0": "咖啡日常", "1": "电影之夜"},
    }
    host.save_cache(legacy)
    star_map = host.build()
    assert [(c["label"], c["motif"], c["label_source"]) for c in star_map["clusters"]] == [
        ("咖啡日常", None, "llm"), ("电影之夜", None, "llm"),
    ]

    # Its names are keyed by rank only, so a changed corpus drops all of them.
    host.save_facts(_topics(t0=9, t1=10))
    star_map = host.build()
    assert star_map["labels_source"] == "medoid"
    assert {c["label_source"] for c in star_map["clusters"]} == {"medoid"}

    later = T0 + timedelta(days=8)
    reply = {"0": {"title": "电影之夜", "motif": "cloud-moon"}, "1": {"title": "咖啡日常", "motif": "none"}}
    res = await host.label(reply, force=False, now=later)
    assert res["skipped"] is False and res["labels"] == {"0": "电影之夜", "1": "咖啡日常"}
    assert host.cache() == {
        "version": 2,
        "corpus_hash": star_map["corpus_hash"],
        "generated_at": later.isoformat(),
        "language": "zh",
        "labels": {"0": "电影之夜", "1": "咖啡日常"},
        "clusters": [
            _entry("电影之夜", "cloud-moon", _uids(1, *range(10))),
            _entry("咖啡日常", None, _uids(0, *range(9))),
        ],
    }


@pytest.mark.asyncio
async def test_background_run_calls_no_model_when_every_cluster_has_a_name(host):
    host.save_facts(_topics(t0=9, t1=8))
    await host.label(NAMED, force=True)
    before = host.cache()
    host.save_facts(_topics(t0=9, t1=10))
    res = await host.label({}, force=False, now=T0 + timedelta(days=8))
    assert (res["skipped"], res["reason"]) == (True, "all_labeled")
    assert res["labels"] == {"0": "电影之夜", "1": "咖啡日常"}
    assert len(host.prompts) == 1 and host.cache() == before


@pytest.mark.asyncio
async def test_background_run_names_only_the_new_cluster(host):
    host.save_facts(_topics(t0=9, t1=8))
    await host.label(NAMED, force=True)
    # The new topic becomes the largest cluster, so every rank shifts.
    host.save_facts(_topics(t0=10, t1=8, t2=12))

    # The weekly interval still applies.
    res = await host.label({}, force=False, now=T0 + timedelta(days=6))
    assert (res["skipped"], res["reason"]) == (True, "within_cooldown")

    reply = {"0": {"title": "深夜游戏", "motif": "retro-gamepad"}, "1": {"title": "不该改", "motif": "paw"}}
    res = await host.label(reply, force=False, now=T0 + timedelta(days=8))
    assert res["labels"] == {"0": "深夜游戏", "1": "咖啡日常", "2": "电影之夜"}

    prompt = host.prompts[-1]
    assert "topic 2 note" in prompt and "topic 0 note" not in prompt and "topic 1 note" not in prompt
    # Pictures in use are not offered again; the first naming offered all of them.
    assert "retro-gamepad" in prompt and "cat-teacup" not in prompt and "cloud-moon" not in prompt
    assert "cat-teacup" in host.prompts[0] and "{MOTIFS}" not in host.prompts[0]

    clusters = _by_topic(host.build())
    assert {t: (c["label"], c["motif"]) for t, c in clusters.items()} == {
        0: ("咖啡日常", "cat-teacup"), 1: ("电影之夜", "cloud-moon"), 2: ("深夜游戏", "retro-gamepad"),
    }
    # A kept name stays tied to the members it was made for.
    assert host.cache()["clusters"][1]["member_uids"] == _uids(0, *range(9))


@pytest.mark.asyncio
async def test_background_run_names_everything_again_in_a_new_language(host):
    host.save_facts(_topics(t0=9, t1=8))
    await host.label(NAMED, force=True)
    host.save_facts(_topics(t0=9, t1=10))
    reply = {"0": {"title": "Movie Nights", "motif": "cloud-moon"}, "1": {"title": "Coffee", "motif": "cat-teacup"}}
    res = await host.label(reply, force=False, now=T0 + timedelta(days=8), language="en")
    assert res["labels"] == {"0": "Movie Nights", "1": "Coffee"}
    assert host.cache()["language"] == "en"


@pytest.mark.asyncio
async def test_manual_run_names_every_cluster_again(host):
    host.save_facts(_topics(t0=9, t1=8))
    await host.label(NAMED, force=True)
    reply = {"0": {"title": "早晨拿铁", "motif": "cat-teacup"}, "1": {"title": "周五影院", "motif": "ribbon"}}
    res = await host.label(reply, force=True, now=T0 + timedelta(hours=1))
    assert res["labels"] == {"0": "早晨拿铁", "1": "周五影院"}
    assert [c["motif"] for c in res["star_map"]["clusters"]] == ["cat-teacup", "ribbon"]


@pytest.mark.asyncio
async def test_erasing_another_subject_drops_the_names_it_took_part_in(host):
    facts = _topics(t0=9, t1=8)
    guest = {"subject_kind": "person", "subject_id": "guest", "scope": "group"}
    facts[0].update(guest)
    host.save_facts(facts)
    await host.label(NAMED, force=True)

    # Losing one of the owner's own memories keeps the name.
    host.save_facts(facts[:-1])
    assert _by_topic(host.build())[1]["label"] == "电影之夜"

    # An edited memory has no vector until it is embedded again, but it still exists.
    host.save_facts([{**facts[0], "embedding": None}, *facts[1:]])
    assert _by_topic(host.build())[0]["label"] == "咖啡日常"
    res = await host.label({}, force=False, now=T0 + timedelta(days=8))
    assert res["reason"] == "all_labeled"

    # The guest's memory may be what the name is about, so its cluster has none now,
    # even after the guest is remembered again.
    again = {**_fact(0, 20), **guest}
    for remaining in (facts[1:], [*facts[1:], again]):
        host.save_facts(remaining)
        clusters = _by_topic(host.build())
        assert (clusters[0]["label_source"], clusters[0]["motif"]) == ("medoid", None)
        assert (clusters[1]["label"], clusters[1]["motif"]) == ("电影之夜", "cloud-moon")

    res = await host.label({"0": {"title": "新的咖啡"}}, force=False, now=T0 + timedelta(days=8))
    assert res["labels"] == {"0": "新的咖啡", "1": "电影之夜"}


@pytest.mark.asyncio
async def test_a_name_dropped_by_an_erase_is_replaced_though_the_hash_is_unchanged(host):
    facts = _topics(t0=9, t1=8)
    facts[0].update({"subject_kind": "person", "subject_id": "guest", "scope": "group"})
    host.save_facts(facts)
    await host.label(NAMED, force=True)

    # A background naming lands while the guest's memory waits for its new vector,
    # so the saved corpus hash does not cover that memory.
    others = [*facts[1:], *_topics(t2=3)]
    host.save_facts([{**facts[0], "embedding": None}, *others])
    named = T0 + timedelta(days=8)
    await host.label({"2": {"title": "深夜游戏"}}, force=False, now=named)

    host.save_facts(others)
    assert host.build()["corpus_hash"] == host.cache()["corpus_hash"]
    res = await host.label({}, force=False, now=named + timedelta(days=1))
    assert res["reason"] == "within_cooldown"
    res = await host.label({"0": {"title": "新的咖啡"}}, force=False, now=named + timedelta(days=8))
    assert res["labels"] == {"0": "新的咖啡", "1": "电影之夜", "2": "深夜游戏"}


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["zh-CN", "en"])
async def test_background_run_still_waits_for_a_memory_change(host, language):
    host.save_facts(_topics(t0=9, t1=8))
    await host.label({"0": {"title": "咖啡日常"}}, force=True)
    res = await host.label({}, force=False, now=T0 + timedelta(days=30), language=language)
    assert res["reason"] == "corpus_unchanged" and len(host.prompts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("guard", ["absent", "current", "retired"])
async def test_late_background_result_does_not_undo_a_manual_refresh(host, guard):
    host.save_facts(_topics(t0=9, t1=8))
    await host.label(NAMED, force=True)
    host.save_facts(_topics(t0=9, t1=8, t2=3))
    later = T0 + timedelta(days=8)

    async def _manual():
        reply = {"0": {"title": "早晨拿铁"}, "1": {"title": "周五影院"}, "2": {"title": "像素农场"}}
        await host.label(reply, force=True, now=later + timedelta(seconds=5))

    async def commit(write):
        return None if guard == "retired" else await write()

    res = await host.label(
        {"2": {"title": "深夜游戏"}}, force=False, now=later, meanwhile=_manual,
        commit=None if guard == "absent" else commit,
    )
    reason = "publication_changed" if guard == "retired" else "superseded"
    assert (res["skipped"], res["reason"]) == (True, reason)
    assert host.cache()["labels"] == {"0": "早晨拿铁", "1": "周五影院", "2": "像素农场"}


@pytest.mark.asyncio
async def test_failed_naming_keeps_the_cached_names(host):
    host.save_facts(_topics(t0=9, t1=8))
    await host.label(NAMED, force=True)
    host.save_facts(_topics(t0=9, t1=8, t2=3))
    with pytest.raises(ValueError):
        await host.label({}, force=False, now=T0 + timedelta(days=8))
    clusters = _by_topic(host.build())
    assert (clusters[0]["label"], clusters[1]["label"]) == ("咖啡日常", "电影之夜")
    res = await host.label({}, force=False, now=T0 + timedelta(days=9))
    assert res["reason"] == "failure_cooldown" and len(host.prompts) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("value,label,motif", [
    ({"title": "咖啡日常", "motif": "cat-teacup"}, "咖啡日常", "cat-teacup"),
    ({"title": " 咖啡日常 ", "motif": " Cat-Teacup "}, "咖啡日常", "cat-teacup"),
    ({"title": "咖啡日常", "motif": "none"}, "咖啡日常", None),
    ({"title": "咖啡日常", "motif": "dragon"}, "咖啡日常", None),
    ({"title": "咖啡日常", "motif": ["paw"]}, "咖啡日常", None),
    ({"title": "咖啡日常"}, "咖啡日常", None),
    ("咖啡日常", "咖啡日常", None),
])
async def test_reply_titles_and_motifs(host, value, label, motif):
    host.save_facts(_topics(t0=16))
    res = await host.label({"0": value}, force=True)
    cluster = res["star_map"]["clusters"][0]
    assert (cluster["label"], cluster["motif"], cluster["label_source"]) == (label, motif, "llm")


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [{"motif": "paw"}, {"title": ""}, {"title": ["x"]}, None, 3])
async def test_reply_without_a_title_names_nothing(host, value):
    host.save_facts(_topics(t0=16))
    with pytest.raises(ValueError):
        await host.label({"0": value}, force=True)


def test_motif_ids_match_the_frontend_registry():
    from config import STAR_MAP_MOTIF_IDS

    registry = REPO_ROOT / "frontend" / "shared" / "plugin-motifs" / "pluginCardMotifs.ts"
    specs = re.findall(r"^\s+id: '([a-z0-9-]+)',$", registry.read_text(encoding="utf-8"), re.M)
    assert list(STAR_MAP_MOTIF_IDS) == specs
