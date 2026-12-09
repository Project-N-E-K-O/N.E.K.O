"""Replay synthetic private chats through desktop profile maintenance and a real consent receipt."""
import json
import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401
from services.chat_sync.profile_sharing import sync_profile_sharing
from tests.unit.test_chat_sync_runtime import OWNER, UID, setup_runtime
from tests.unit.test_shared_user_profile import _make_store, _write_char_json


def setup_profile(tmp_path):
    roles = {"猫娘": {"Neko": {"_reserved": {"character_uid": UID}}, "Peer": {}}}
    store = _make_store(tmp_path, characters=roles)
    store._config_manager.app_docs_dir = tmp_path
    return roles, store


def write_facts(tmp_path, name, facts):
    _write_char_json(tmp_path, name, "persona.json", {"master": {"facts": facts}})


async def disable_neko(tmp_path, roles):
    runtime, _, _ = setup_runtime(tmp_path)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Neko")
        config = SimpleNamespace(aload_characters=AsyncMock(side_effect=lambda: deepcopy(roles)),
                                 save_characters=lambda value: roles.update(deepcopy(value)))
        async def commit(save, value):
            save(value)
        request = AsyncMock(return_value={"ownerId": OWNER, "characterSyncId": UID, "enabled": False, "revision": 2})
        await sync_profile_sharing(config, "Neko", runtime.state.binding(UID), request, commit)
        assert request.await_count == 1
        assert roles["猫娘"]["Neko"]["_reserved"]["profile_sharing_receipt"]["enabled"] is False
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("previous_version", [False, True])
async def test_equal_words_from_another_day_do_not_authorize_the_private_date(tmp_path, monkeypatch, previous_version):
    roles, store = setup_profile(tmp_path)
    line = "I visited the planetarium."
    for name, day in (("Neko", "2026-10-21"), ("Peer", "2026-04-03")):
        rows = [{"id": "visit", "text": line, "created_at": day, "event_start_at": day, "event_when_raw": "today"}]
        if name == "Peer":
            rows += [{"id": str(i), "text": t} for i, t in enumerate(
                ["I draw maps.", "I knit scarves.", "I read poetry."])]
        write_facts(tmp_path, name, rows)
    claim = "Visited the planetarium on October 21."
    async def model(prompt):
        citation = next(row for row in prompt.splitlines() if line in row and "2026-10-21" in row)
        evidence_id = re.search(r"ev_\d+", citation).group()
        return [{"op": "add", "section": "identity", "text": claim, "evidence_ids": [evidence_id]}]
    monkeypatch.setattr(store, "_acall_incremental_model", model)
    assert (await store.amaintain_incremental())["added"] == 1
    if previous_version:
        # Previous clients pooled both dates as alternatives for the newest dated claim.
        peer, _ = store.collect_private_user_evidence(characters_data={"猫娘": {"Peer": {}}})
        april = next(row["source_key"] for row in peer if row["text"] == line)
        saved = store.load_profile()
        entry = saved["identity"][0]
        entry.pop("source_groups_version", None)
        entry["source_keys"] = list(dict.fromkeys(entry["source_keys"] + [april]))
        entry["source_groups"] = [entry["source_keys"]]
        Path(store.profile_path).write_text(json.dumps(saved))
    render = lambda: store.render_for_dialog("en", character_name="Peer", characters_data=roles)
    assert claim in render()
    await disable_neko(tmp_path, roles)
    remaining, _ = store.collect_private_user_evidence(characters_data=roles)
    visits = [r for r in remaining if r["text"] == line]
    assert visits and all("2026-04-03" in r["timing"] for r in visits)
    # Peer asks: "When did I last visit the planetarium?"
    assert claim not in render()


@pytest.mark.asyncio
async def test_direct_confirmation_survives_withdrawal_of_a_separate_multi_fact_proof(tmp_path, monkeypatch):
    roles, store = setup_profile(tmp_path)
    details = ["I bind tiny books.", "I use linen for their covers."]
    other = ["I draw maps.", "I knit scarves."]
    direct = "I make linen-bound miniature books."
    claim = "Makes linen-bound miniature books."
    entries = lambda turns: [{"id": str(i), "text": line} for i, line in enumerate(turns)]
    write_facts(tmp_path, "Neko", entries(details))
    write_facts(tmp_path, "Peer", entries(other))
    calls = []
    async def model(prompt):
        wanted = details if not calls else [direct]
        ids = [re.search(r"ev_\d+", next(row for row in prompt.splitlines() if line in row)).group() for line in wanted]
        calls.append(wanted)
        return [{"op": "add", "section": "identity", "text": claim, "evidence_ids": ids}]
    monkeypatch.setattr(store, "_acall_incremental_model", model)
    t0 = datetime(2026, 10, 1).timestamp()
    assert (await store.amaintain_incremental(now=t0))["added"] == 1
    write_facts(tmp_path, "Peer", entries(other + [direct]))
    result = await store.amaintain_incremental(now=t0 + 30 * 3600)
    assert result.get("saved") and calls == [details, [direct]], result
    render = lambda: store.render_for_dialog("en", character_name="Peer", characters_data=roles)
    assert claim in render()
    await disable_neko(tmp_path, roles)
    remaining, _ = store.collect_private_user_evidence(characters_data=roles)
    assert any(r["text"] == direct for r in remaining)
    # Peer asks: "What kind of books did I tell you I make?"
    assert claim in render()


@pytest.mark.asyncio
@pytest.mark.parametrize("withdraw_full_source", [False, True], ids=["remove-brief-confirmation", "remove-private-reason"])
@pytest.mark.parametrize("brief_first", [False, True], ids=["full-first", "brief-first"])
async def test_coffee_preference_only_requires_its_full_witness(tmp_path, monkeypatch, withdraw_full_source, brief_first):
    roles, store = setup_profile(tmp_path)
    original = "I like coffee because it reminds me of Sunday breakfast."
    confirmation = "I like coffee."
    reason = "Reminds me of Sunday breakfast."
    full_role, brief_role = ("Neko", "Peer") if withdraw_full_source else ("Peer", "Neko")
    brief, full = (brief_role, confirmation), (full_role, original)
    first, second = (brief, full) if brief_first else (full, brief)
    first_chats = [first[1], "I draw boats.", "I collect old maps.", "I grow pears."]
    write_facts(tmp_path, first[0], [{"id": str(i), "text": text} for i, text in enumerate(first_chats)])
    calls = []
    async def model(prompt):
        words = second[1] if calls else first[1]
        line = next(row for row in prompt.splitlines() if words in row and "ev_" in row)
        calls.append(words)
        return [{"op": "add", "section": "interests", "topic": "Coffee", "polarity": "positive",
                 "evidence_ids": [re.search(r"ev_\d+", line).group()], **({"why": reason} if words == original else {})}]
    monkeypatch.setattr(store, "_acall_incremental_model", model)
    t0 = datetime(2026, 10, 1).timestamp()
    render = lambda: store.render_for_proactive_phase1("en", character_name="Peer", characters_data=roles, now=t0 + 30 * 3600)
    assert (await store.amaintain_incremental(now=t0))["added"] == 1
    assert (reason in render()) == (not brief_first)
    write_facts(tmp_path, second[0], [{"id": "second", "text": second[1]}])
    assert (await store.amaintain_incremental(now=t0 + 30 * 3600))["refined"] == 1
    assert reason in render() and calls == [first[1], second[1]]
    await disable_neko(tmp_path, roles)
    visible, _ = store.collect_private_user_evidence(characters_data=roles)
    surviving = confirmation if withdraw_full_source else original
    assert any(row["text"] == surviving for row in visible)
    # Peer: "Which drink do I enjoy at breakfast, and why?"
    assert "Coffee" in render()
    if withdraw_full_source:
        assert reason not in render()
    else:
        assert reason in render()


@pytest.mark.asyncio
@pytest.mark.parametrize("withdraw_newer", [False, True], ids=["withdraw-earlier", "withdraw-newer"])
async def test_two_independent_reasons_establish_the_same_interest(tmp_path, monkeypatch, withdraw_newer):
    roles, store = setup_profile(tmp_path)
    first = "I like woodcuts because of the crisp lines."
    second = "I like woodcuts because my uncle taught me."
    first_reason, next_reason = "Enjoys the crisp lines.", "An uncle taught the craft."
    earlier, newer = ("Peer", "Neko") if withdraw_newer else ("Neko", "Peer")
    first_chats = [first, "I draw boats.", "I collect old maps.", "I grow pears."]
    write_facts(tmp_path, earlier, [{"id": str(i), "text": t} for i, t in enumerate(first_chats)])
    calls = []
    async def respond(prompt):
        words, why = (second, next_reason) if calls else (first, first_reason)
        line = next(row for row in prompt.splitlines() if words in row and "ev_" in row)
        calls.append(words)
        return [{"op": "add", "section": "interests", "topic": "Woodcuts", "polarity": "positive",
                 "why": why, "evidence_ids": [re.search(r"ev_\d+", line).group()]}]
    monkeypatch.setattr(store, "_acall_incremental_model", respond)
    t0 = datetime(2026, 10, 1).timestamp()
    def render():
        return store.render_for_proactive_phase1("en", character_name="Peer", characters_data=roles, now=t0+30*3600)
    assert (await store.amaintain_incremental(now=t0))["added"] == 1
    assert first_reason in render()
    write_facts(tmp_path, newer, [{"id": "private-reason", "text": second}])
    assert (await store.amaintain_incremental(now=t0+30*3600))["refined"] == 1
    assert calls == [first, second] and next_reason in render()
    await disable_neko(tmp_path, roles)
    rows, _ = store.collect_private_user_evidence(characters_data=roles)
    assert any(row["text"] == (first if withdraw_newer else second) for row in rows)
    # Peer: "Did I tell you that I like woodcuts?"
    assert (next_reason if withdraw_newer else first_reason) not in render()
    assert "Woodcuts" in render()


@pytest.mark.parametrize("known_count", [6, 7])
def test_profile_citation_limit_counts_resolved_evidence(known_count):
    from memory.user_profile import UserProfileStore, _empty_profile
    known = {f"ev_{i}": [f"source_{i}"] for i in range(known_count)}
    op = {"section": "identity", "op": "add", "text": "Makes miniature books.",
          "evidence_ids": ["unknown", *known]}
    profile = _empty_profile()
    counts = UserProfileStore._apply_ops_to_profile(profile, [op], allowed_ops=frozenset({"add"}),
                                                    evidence_id_to_source_keys=known, now=1)
    assert counts["added"] == (known_count == 6)
    assert counts["rejected"] == (known_count > 6)
