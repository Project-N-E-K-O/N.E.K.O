"""Passive recall must keep the stated correction without modifying chat history."""

from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import memory.embeddings as emb
from main_logic.turn_context import abuild_turn_context
from memory import turn_context as mtc
from tests.unit.test_memory_turn_context import _no_vectors, _stores
from tests.unit.test_pinned_facts import _fact_store, _install_model, _Model, _pin, _read_file, _store
from tests.unit.test_turn_context_request_view import _client, _text_step, _view
from utils.llm_client import HumanMessage


pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(emb, "get_embedding_service", _no_vectors)
    monkeypatch.setattr("memory.stop_names.collect_stop_names", lambda *args, **kwargs: [])


@pytest.mark.asyncio
@pytest.mark.parametrize("setting, enabled", [(None, True), ("0", False), ("1", True)])
async def test_original_observations_survive_a_correction_and_reopen(tmp_path, monkeypatch, setting, enabled):
    if setting is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", setting)
    name = "Neko"
    facts, _ = _fact_store(tmp_path)
    pins = _store(tmp_path)
    facts.attach_pinned_fact_store(pins)
    model = _install_model(monkeypatch, _Model())
    source = []
    when = datetime.now().replace(microsecond=0) - timedelta(hours=2)
    for index, label in enumerate(("IndigoMoth", "JadeCrane"), 1):
        text = f"The project is now called {label}."
        timestamp = when + timedelta(minutes=index)
        msg = HumanMessage(text, additional_kwargs={
            "memory_source_id": f"sync:{index:032x}",
            "memory_source_created_at": int(timestamp.timestamp() * 1000),
        })
        source.append(msg)
        if index == 2:
            previous = pins.get_active(name)[0]
            model.answer = [{"candidate": 1, "action": "replace", "target": previous["id"]}]
        facts._allm_extract_facts = AsyncMock(return_value=[_pin(text, source_indices=[1])])
        await facts.aextract_facts_and_detect_signals(name, [msg], judge=False, conversation_at=timestamp)
        assert pins.get_active(name)[0]["text"] == text

    journal = _read_file(tmp_path, name)
    assert ("fact_ref" in journal["facts"][0]) == enabled
    assert ("replaced_by_ref" in journal["history"][0]) == enabled
    assert len(model.prompts) == 1 and "fact_ref" not in model.prompts[0]
    reloaded, _ = _fact_store(tmp_path)
    reloaded.attach_pinned_fact_store(_store(tmp_path))
    before = deepcopy(await reloaded.aload_facts(name))
    assert [item["text"] for item in before] == [m.content for m in source]
    _, reflections, persona = _stores(tmp_path)
    question = "What is my project now called?"

    async def ask():
        result = await mtc.amemory_turn_context(
            character_name=name, text=question, fact_store=reloaded, reflection_engine=reflections,
            persona_manager=persona, config_manager=MagicMock(), budget_ms=1000, language="en",
        )
        return result["context"]

    prompt = await ask()
    assert ("IndigoMoth" not in prompt) == enabled and "JadeCrane" in prompt
    assert _store(tmp_path).current_observations("Other", before) == before
    assert await reloaded.aload_facts(name) == before
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    fallback = await ask()
    assert "IndigoMoth" in fallback and "JadeCrane" in fallback
    # A legacy mention writer strips the active reference but retains the journal.
    assert pins.record_mentions(name, source[1].content) == [previous["id"]]
    assert "fact_ref" not in _read_file(tmp_path, name)["facts"][0]
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    assert await ask() == prompt
    assert await reloaded.aload_facts(name) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("renew", [False, True])
@pytest.mark.parametrize("repetitions", [1, 2])
async def test_confirming_new_name_keeps_old_name_out_after_reopen(tmp_path, monkeypatch, renew, repetitions):
    name = "Neko"
    facts, _ = _fact_store(tmp_path)
    pins = _store(tmp_path)
    facts.attach_pinned_fact_store(pins)
    model = _install_model(monkeypatch, _Model())
    when = datetime.now().replace(microsecond=0) - timedelta(hours=2)

    async def ask_after_reopen():
        reloaded, _ = _fact_store(tmp_path)
        reloaded.attach_pinned_fact_store(_store(tmp_path))
        _, reflections, persona = _stores(tmp_path)
        result = await mtc.amemory_turn_context(
            character_name=name, text="What is my project now called?", fact_store=reloaded,
            reflection_engine=reflections, persona_manager=persona, config_manager=MagicMock(),
            budget_ms=1000, language="en",
        )
        return result["context"]

    for index, label in enumerate(("IndigoMoth", "JadeCrane", "JadeCrane"), 1):
        text = f"The project is now called {label}."
        messages, candidates = [], []
        for offset in range(repetitions if index == 3 else 1):
            timestamp = when + timedelta(minutes=index + offset)
            messages.append(HumanMessage(text, additional_kwargs={
                "memory_source_id": f"sync:{index + offset:032x}",
                "memory_source_created_at": int(timestamp.timestamp() * 1000),
            }))
            candidates.append(dict(_pin(text, source_indices=[offset + 1]), pin=index != 3 or renew))
        if index > 1:
            action = "replace" if index == 2 else "renew"
            model.answer = [{"candidate": 1, "action": action, "target": pins.get_active(name)[0]["id"]}]
        facts._allm_extract_facts = AsyncMock(return_value=candidates)
        await facts.aextract_facts_and_detect_signals(name, messages, judge=False, conversation_at=timestamp)
        if index == 2:
            before = deepcopy(await facts.aload_facts(name))
            assert "IndigoMoth" not in await ask_after_reopen()

    result = await ask_after_reopen()
    assert "IndigoMoth" not in result and result.count("JadeCrane") == 1
    rows = await facts.aload_facts(name)
    assert rows[0] == before[0]
    assert [(r["id"], r["created_at"], r["text"]) for r in rows] == [
        (r["id"], r["created_at"], r["text"]) for r in before
    ]
    assert set(rows[1]["source_message_ids"]) == {f"sync:{i:032x}" for i in range(2, 3 + repetitions)}
    assert pins.get_active(name)[0]["renew_count"] == int(renew)
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    assert "IndigoMoth" in await ask_after_reopen()


@pytest.mark.asyncio
async def test_confirmation_after_unlinked_replacement_preserves_the_gap(tmp_path, monkeypatch):
    name = "Neko"
    facts, _ = _fact_store(tmp_path)
    pins = _store(tmp_path)
    facts.attach_pinned_fact_store(pins)
    model = _install_model(monkeypatch, _Model())
    when = datetime.now().replace(microsecond=0) - timedelta(hours=2)
    # A predates version links. B is confirmed in a later turn, then replaced by C.
    for index, label in enumerate(("IndigoMoth", "JadeCrane", "JadeCrane", "AmberFox"), 1):
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0" if index == 1 else "1")
        text = f"The project is now called {label}."
        timestamp = when + timedelta(minutes=index)
        msg = HumanMessage(text, additional_kwargs={
            "memory_source_id": f"sync:{index:032x}",
            "memory_source_created_at": int(timestamp.timestamp() * 1000),
        })
        if index in (2, 4):
            model.answer = [{"candidate": 1, "action": "replace", "target": pins.get_active(name)[0]["id"]}]
        candidate = dict(_pin(text, source_indices=[1]), pin=index != 3)
        facts._allm_extract_facts = AsyncMock(return_value=[candidate])
        await facts.aextract_facts_and_detect_signals(name, [msg], judge=False, conversation_at=timestamp)
        if index == 2:
            gap = _read_file(tmp_path, name)["history"][0]
            assert not {"fact_ref", "replaced_by_ref"}.intersection(gap)
            assert pins.get_active(name)[0]["fact_ref"]

    reloaded, _ = _fact_store(tmp_path)
    a, b, c = await reloaded.aload_facts(name)
    assert _read_file(tmp_path, name)["history"][0] == gap
    assert _store(tmp_path).current_observations(name, [a, b, c]) == [a, c]


def _project_fact(index, name):
    at = f"2026-01-0{index}T12:00:00"
    return dict(
        id=f"f{index}", entity="master", source="user_observation", importance=9,
        text=f"The project is now called {name}.", created_at=at,
        source_message_ids=[f"sync:{index:032x}"], source_created_at=at,
    )


def _pin_project(store, row, target=None):
    from memory.pinned_facts import pin_candidates_from_extracted
    from memory.pinned_observations import link_observation

    raw = dict(text=row["text"], entity="master", pin=True, pin_ttl_days=14)
    linked = link_observation("Neko", raw, row)
    (candidate,) = pin_candidates_from_extracted([linked])
    store.apply_decisions("Neko", [candidate], [("replace" if target else "add", target)])
    return store.get_active("Neko")[0]["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_pending_project_rename_reaches_chat_once_after_reopen(tmp_path, monkeypatch, provider):
    monkeypatch.setattr("main_logic.omni_offline_client._genai_support._GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    old, new = _project_fact(1, "IndigoMoth"), _project_fact(2, "JadeCrane")
    initial = deepcopy([old, new])
    facts, reflections, persona = _stores(tmp_path, facts=[old, new])
    name = "Neko"
    question = "What is my project now called?"

    async def ask(start=None):
        facts._pinned_fact_store = _store(tmp_path)
        result = await mtc.amemory_turn_context(
            character_name=name, text=question, fact_store=facts, reflection_engine=reflections,
            persona_manager=persona, config_manager=MagicMock(), budget_ms=1000, language="en",
            session_started_at=start,
        )
        client = _client(provider)
        client.script = [_text_step(provider, "OK")]
        await client.stream_text(question, turn_context=await abuild_turn_context({"memory": result}, "en"))
        wire = "\n".join(text for _, text, _ in _view(client.requests[-1], provider))
        for marker in ("fact_ref", "replaced_by_ref", "memory_ids", old["id"], new["id"]):
            assert marker not in wire
        counts = wire.count("IndigoMoth"), wire.count("JadeCrane")
        if counts == (0, 1):
            assert client.excluded_turn_context_memory_ids() == [new["id"]]
        return counts

    store = _store(tmp_path)
    target = _pin_project(store, old)
    assert await ask() == (1, 1)
    _pin_project(store, new, target)
    assert await ask() == (0, 1)
    assert await ask(datetime(2026, 1, 2)) == (0, 0)  # New already in the live conversation.
    assert facts.aload_facts.return_value == initial
    with patch.object(type(store), "_read_unlocked", side_effect=OSError):
        assert await ask() == (1, 1)
    facts.aload_facts.return_value = [new]
    assert await ask() == (0, 1)


def test_live_pin_replacement_tracks_exact_versions_only(tmp_path):
    from memory import pinned_facts

    a, b, c = [_project_fact(index, text) for index, text in enumerate(("A", "B", "C"), 1)]
    store = _store(tmp_path)
    target = _pin_project(store, a)
    _pin_project(store, b, target)
    other = _project_fact(4, "A")
    with patch.object(pinned_facts, "fact_ref", wraps=pinned_facts.fact_ref) as calls:
        unrelated = [dict(a, text=f"unrelated-{n}") for n in range(500)]
        assert store.current_observations("Neko", [a, b, *unrelated]) == [b, *unrelated]
        assert calls.call_count == 2
    assert store.current_observations("Neko", [a, other, b]) == [other, b]
    assert store.current_observations("Neko", [a, a, b]) == [a, a, b]
    for changed in (dict(a, source_message_ids=[]), dict(a, source_created_at=None),
                    dict(a, source_message_ids=other["source_message_ids"]), dict(a, text="Updated"),
                    dict(a, event_end_at=b["created_at"])):
        assert store.current_observations("Neko", [changed, b]) == [changed, b]
    altered = dict(b, source_created_at=None)
    assert store.current_observations("Neko", [a, altered]) == [a, altered]
    _pin_project(store, c, target)
    assert store.current_observations("Neko", [a, b, c]) == [c]
    assert store.current_observations("Neko", [a, c]) == [c]
    _pin_project(store, other, target)
    assert store.current_observations("Neko", [a, b, c, other]) == [a, other]
    store.apply_decisions("Neko", [dict(text="Cancelled", ttl_days=3)], [("remove", target)])
    assert store.current_observations("Neko", [a, b, c, other]) == [a, b, c, other]


def test_same_wording_requires_fresh_evidence_for_reinstatement(tmp_path):
    from memory.pinned_facts import pin_candidates_from_extracted
    from memory.pinned_observations import link_reassertion

    a, b, repeated = [_project_fact(i, text) for i, text in enumerate(("A", "B", "A"), 1)]
    store = _store(tmp_path)
    target = _pin_project(store, a)
    _pin_project(store, b, target)
    merged = dict(a, source_message_ids=a["source_message_ids"] + repeated["source_message_ids"],
                  source_created_at=repeated["source_created_at"])
    raw = dict(text=a["text"], pin=True, entity="master")

    def candidate(previous, updated, proof):
        linked = link_reassertion("Neko", raw, updated, previous, proof)
        return pin_candidates_from_extracted([linked])[0]

    assert "fact_ref" not in candidate(a, a, a)
    assert "fact_ref" not in candidate(a, merged, a)
    assert "fact_ref" not in candidate(merged, merged, repeated)
    assert "fact_ref" not in candidate(a, dict(merged, text="Unrelated"), repeated)
    assert "fact_ref" not in candidate(a, dict(merged, source_message_ids=a["source_message_ids"]), repeated)
    assert "fact_ref" not in candidate(a, dict(merged, source_message_ids=repeated["source_message_ids"]), repeated)
    assert "fact_ref" not in candidate(merged, dict(merged, source_created_at=a["source_created_at"]), a)
    store.apply_decisions("Neko", [candidate(a, merged, repeated)], [("replace", target)])
    assert _store(tmp_path).current_observations("Neko", [merged, b]) == [merged]


@pytest.mark.asyncio
async def test_repeated_observation_cannot_relink_an_ambiguous_pin(tmp_path):
    import json
    from pathlib import Path

    from memory.pinned_observations import link_reassertion

    a, b, repeated = [_project_fact(i, text) for i, text in enumerate(("A", "B", "B"), 1)]
    store = _store(tmp_path)
    _pin_project(store, b, _pin_project(store, a))
    path = Path(store._file_path("Neko"))
    original = json.loads(path.read_bytes())
    original["facts"].append(dict(original["facts"][0], id="other"))
    path.write_text(json.dumps(original), encoding="utf-8")
    before = path.read_bytes()
    merged = dict(b, source_message_ids=b["source_message_ids"] + repeated["source_message_ids"],
                  source_created_at=repeated["source_created_at"])
    linked = link_reassertion("Neko", dict(text=b["text"], pin=False), merged, b, repeated)
    await store.aadmit_extracted("Neko", [linked])
    assert path.read_bytes() == before
    assert store.current_observations("Neko", [a, merged]) == [a, merged]


def test_legacy_rewrite_needs_every_proven_version(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from memory import pinned_facts

    a, b, c = rows = [_project_fact(i, label) for i, label in enumerate(("A", "B", "C"), 1)]
    store = _store(tmp_path)
    start = pinned_facts._now() - 10
    target = None
    for i, row in enumerate(rows):
        monkeypatch.setattr(pinned_facts, "_now", lambda i=i: start + i)
        target = _pin_project(store, row, target)
    path = Path(store._file_path("Neko"))
    legacy = json.loads(path.read_bytes())
    legacy["facts"][0].pop("fact_ref")  # An older writer preserves the journal only.

    def project(doc, candidates=rows):
        path.write_text(json.dumps(doc), encoding="utf-8")
        before = path.read_bytes()
        result = _store(tmp_path).current_observations("Neko", candidates)
        assert path.read_bytes() == before
        return result

    assert project(legacy) == [c]
    assert project(legacy, [a, c]) == [a, c]
    for row in rows:
        assert project(legacy, [*rows, row]) == [*rows, row]
    for field in ("text_at", "updated_at", "rev", "renew_count"):
        damaged = deepcopy(legacy)
        del damaged["facts"][0][field]
        assert project(damaged) == rows
    for change in (dict(rev=3, renew_count=1), dict(rev=3), dict(text=b["text"]),
                   dict(text_at=start + 3), dict(updated_at=start + 3)):
        damaged = deepcopy(legacy)
        damaged["facts"][0].update(change)
        assert project(damaged) == rows
    for change in (dict(action="remove"), dict(replaced_by_ref="a" * 64),
                   dict(noted_at=start + 0.5), dict(fact_ref=None)):
        damaged = deepcopy(legacy)
        damaged["history"][0].update(change)
        assert project(damaged) == rows
    assert project(dict(legacy, history=legacy["history"][1:])) == rows
    assert project(dict(legacy, facts=legacy["facts"] * 2)) == rows


def test_pin_file_only_read_for_a_possible_replacement_pair(tmp_path):
    store = _store(tmp_path)
    a, b = _project_fact(1, "A"), _project_fact(2, "B")
    target = _pin_project(store, a)
    _pin_project(store, b, target)
    legacy = [dict(a, id=f"old-{i}", source_message_ids=[]) for i in range(500)]
    with patch.object(store, "_read_unlocked", wraps=store._read_unlocked) as read:
        assert store.current_observations("Neko", legacy) is legacy
        one = [a, *legacy]
        assert store.current_observations("Neko", one) is one
        read.assert_not_called()
        assert store.current_observations("Neko", [a, *legacy, b]) == [*legacy, b]
        read.assert_called_once()
        repeated = [a, *legacy, b, a]
        assert store.current_observations("Neko", repeated) is repeated


@pytest.mark.parametrize("source", [1, 2])
def test_late_pin_batch_does_not_retire_a_newer_or_simultaneous_source(tmp_path, source):
    old = _project_fact(2, "Original")
    late = dict(_project_fact(3, "Late"), source_created_at=_project_fact(source, "")["source_created_at"])
    store = _store(tmp_path)
    target = _pin_project(store, old)
    _pin_project(store, late, target)
    assert store.current_observations("Neko", [old, late]) == [old, late]


@pytest.mark.asyncio
@pytest.mark.parametrize("archived", [("f1",), ("f2",), ("f1", "f2")])
async def test_archive_correction_keeps_only_the_current_project_in_passive_recall(tmp_path, monkeypatch, archived):
    from memory.archive_shards import append_fact_archive_sync, read_fact_archive_sync

    old, new = _project_fact(1, "IndigoMoth"), _project_fact(2, "JadeCrane")
    pins = _store(tmp_path)
    _pin_project(pins, new, _pin_project(pins, old))
    active = [row for row in (old, new) if row["id"] not in archived]
    stored = [row for row in (old, new) if row["id"] in archived]
    facts, reflections, persona = _stores(tmp_path, facts=deepcopy(active))
    append_fact_archive_sync(str(tmp_path), stored)
    facts._pinned_fact_store = _store(tmp_path)

    async def ask():
        result = await mtc.amemory_turn_context(
            character_name="Neko", text="What is my project now called?", fact_store=facts,
            reflection_engine=reflections, persona_manager=persona, config_manager=MagicMock(),
            budget_ms=1000, language="en",
        )
        return result["context"]

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    baseline = await ask()
    assert "IndigoMoth" in baseline and "JadeCrane" in baseline
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    current = await ask()
    assert "IndigoMoth" not in current and current.count("JadeCrane") == 1
    lexical, vectors = await mtc._aload_pools("Neko", facts, reflections, persona, None)
    assert [row["id"] for row in lexical] == ["f2"]
    if "f2" in archived:
        assert not {"source", "source_message_ids", "source_created_at"}.intersection(lexical[0])
    assert [row["id"] for row in vectors] == ([] if "f2" in archived else ["f2"])
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    assert await ask() == baseline
    assert read_fact_archive_sync(str(tmp_path)) == stored
    assert facts.aload_facts.return_value == active


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [None, "incomplete", "different", "imported"])
async def test_archive_correction_requires_the_exact_unambiguous_observation(tmp_path, change):
    from memory.archive_shards import append_fact_archive_sync

    old, new = _project_fact(1, "IndigoMoth"), _project_fact(2, "JadeCrane")
    pins = _store(tmp_path)
    _pin_project(pins, new, _pin_project(pins, old))
    facts, reflections, persona = _stores(tmp_path, facts=[new])
    facts._pinned_fact_store = pins
    unrelated = _project_fact(3, "IndigoMoth")
    if change == "incomplete":
        old.pop("source_message_ids")
    elif change == "different":
        old["source_message_ids"] = [f"sync:{9:032x}"]
    elif change == "imported":
        old["external_import"] = True
    append_fact_archive_sync(str(tmp_path), [old, unrelated])

    lexical, _ = await mtc._aload_pools("Neko", facts, reflections, persona, None)
    expected = {"f2", "f3"} if change is None else {"f1", "f2", "f3"}
    assert {row["id"] for row in lexical} == expected
