"""Topic tags work for ordinary imported packs across both retrieval paths."""

import asyncio
import sqlite3
import threading

import pytest

from services.knowledge import querying, service as service_module
from services.knowledge.passive import PASSIVE_LEXICAL_TOP, PASSIVE_PACK_LEADERS, PackEvidence, PackThresholds, recognition_candidate, select_hits
from services.knowledge.retrieval import SemanticMatch
from services.knowledge.store import NAMED_CANDIDATES, StoredEntry
from services.knowledge.topics import TopicGroups, choice_group, content_tags, prefixed_choice_names, resolve_choices
from tests.knowledge_fixtures import _import, _pack, _started

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("kind", ["knowledge", "corpus"])
async def test_imported_translations_share_one_slot_only_within_their_pack(tmp_path, kind):
    service = await _started(tmp_path)
    try:
        for pack, editions in [
            ("library", [("Loan", "en"), ("Prêt", "fr"), ("Emprunt", "fr-ca")]),
            ("workshop", [("Rental", "en")]),
        ]:
            await _import(service, _pack(pack, material_type=kind, entries=[
                {"title": title, "terms": {"alias": ["ticket"]}, "content": title,
                 "tags": [f"translation:service:{locale}"]}
                for title, locale in editions
            ]))
            await service.set_pack_enabled(pack, True)
            await service.set_pack_auto_context(pack, True)

        expected = {"library/emprunt", "workshop/rental"}
        lookup = await service.query(query="ticket", language="fr-CA", limit=2)
        assert set(lookup["card_ids"]) == expected
        turn = await service.turn_context(text="ticket", language="fr-CA")
        assert set(turn[kind]["card_ids"]) == expected
        carried = await service.turn_context(text="ticket", language="en", exclude_card_ids=["library/emprunt"])
        assert carried[kind]["card_ids"] == ["workshop/rental"]
        disabled = await service.set_entry_disabled("library", "Emprunt", True)
        assert set(disabled["revoked_card_ids"]) == {"library/loan", "library/prêt", "library/emprunt"}
        fallback = await service.turn_context(text="ticket", language="fr-CA")
        assert fallback[kind]["card_ids"] == ["workshop/rental"]
        assert (await service.query(query="ticket", language="en"))["card_ids"] == ["workshop/rental"]
        await service.set_entry_disabled("library", "Loan", False)
        assert set((await service.query(query="ticket", language="fr-CA"))["card_ids"]) == expected
        assert (await service.query(query="translation"))["result"] == "miss"
    finally:
        await service.stop()


async def test_retired_alias_cleanup_uses_only_unambiguous_aliases_in_the_same_pack(tmp_path):
    service = await _started(tmp_path)
    try:
        loan = {"title": "Loan", "content": "Loan", "tags": ["translation:loan:en"],
                "terms": {"alias": ["Borrow", "Desk", "Shared"], "recognition": ["Question"]}}
        desk = {"title": "Desk", "content": "Desk", "tags": ["translation:desk:en"],
                "terms": {"alias": ["Shared", "Counter"]}}
        await _import(service, _pack("library", entries=[loan, desk]))
        await _import(service, _pack("other", entries=[{**desk, "terms": {"alias": ["Borrow"]}}]))
        await service.set_entry_disabled("library", "Desk", True)
        remaining = {"borrow", "desk", "shared", "question", "counter", "unknown"}
        assert service._store.retired_aliases_for_titles("library", {"loan"}, remaining) == {"borrow"}
    finally:
        await service.stop()


async def test_failed_topic_toggle_rolls_back_a_mixed_legacy_selection(tmp_path, monkeypatch):
    service = await _started(tmp_path)
    try:
        # The original pack allowed one edition to be disabled independently.
        cards = [{"title": title, "content": "Hours"} for title in ("Hours", "Horaires")]
        await _import(service, _pack("library", entries=cards))
        await service.set_entry_disabled("library", "Hours", True)
        for card, language in zip(cards, ["en", "fr"]):
            card["tags"] = [f"translation:hours:{language}"]
        await _import(service, _pack("library", entries=cards))

        def full(*args):
            raise OSError("disk full")

        monkeypatch.setattr(service_module, "save_registry", full)
        for disabled in (True, False):
            with pytest.raises(OSError, match="disk full"):
                await service.set_entry_disabled("library", "Horaires", disabled)
            assert service._store.get_entry("library", "Hours").disabled
            assert not service._store.get_entry("library", "Horaires").disabled
            assert service._registry.packs["library"].disabled_titles == ("hours",)
    finally:
        await service.stop()


async def test_ambiguous_name_policy_is_per_card_and_preserves_full_questions(tmp_path):
    service = await _started(tmp_path)
    try:
        await _import(service, _pack("reader", entries=[
            {"title": "Night mode", "terms": {"recognition": ["How do I dim the reader?"]},
             "tags": ["Match:Whole-Name"], "content": "Dim the reader display."},
            {"title": "Bookmark ribbon", "content": "Mark this page."},
        ]))
        await service.set_pack_auto_context("reader", True)
        for query, expected in [
            ("«Night mode»", ["reader/night mode"]),
            ("How do I dim the reader?", ["reader/night mode"]),
            ("How does night mode work on a bicycle light?", []),
            ("Where is the bookmark ribbon on my reader?", ["reader/bookmark ribbon"]),
        ]:
            response = await service.turn_context(text=query)
            assert response["knowledge"]["card_ids"] == expected
    finally:
        await service.stop()


async def test_carried_translations_are_removed_before_the_candidate_limits(tmp_path):
    service = await _started(tmp_path)
    try:
        common = {"terms": {"alias": ["ticket"]}, "content": "Ticket information"}
        editions = [
            {**common, "title": f"Edition {i}", "tags": [f"translation:renew:fr-{i:03d}"]}
            for i in range(NAMED_CANDIDATES + 1)
        ]
        await _import(service, _pack("library", entries=[*editions, {**common, "title": "Returns", "content": "Library hours. " * 80}]))
        await service.set_pack_auto_context("library", True)
        lookup = await service.query(query="ticket", limit=2)
        assert len(lookup["card_ids"]) == 2 and "library/returns" in lookup["card_ids"]
        result = await service.turn_context(text="ticket", exclude_card_ids=["library/edition 0"])
        assert result["knowledge"]["card_ids"] == ["library/returns"]
    finally:
        await service.stop()


@pytest.mark.parametrize("room_for_refill", [False, True])
async def test_slow_optional_refill_preserves_rendered_hits(tmp_path, monkeypatch, room_for_refill):
    service = await _started(tmp_path)
    started = threading.Event()
    release = threading.Event()
    try:
        monkeypatch.setattr(querying, "LEXICAL_CANDIDATES", 2)
        monkeypatch.setattr(querying, "QUERY_RENDER_RESERVE_SECONDS", 0.15 if room_for_refill else 5.0)
        await _import(service, _pack("library", entries=[
            {"title": title, "terms": {"alias": ["ticket"]}, "content": "Ticket", "tags": [f"translation:renew:{lang}"]}
            for title, lang in [("Loan", "en"), ("Prêt", "fr")]
        ]))
        search = service._store.lexical_candidates

        def delayed(*args, **kwargs):
            if kwargs.get("exclude_ids"):
                started.set()
                release.wait(2)
            return search(*args, **kwargs)

        monkeypatch.setattr(service._store, "lexical_candidates", delayed)
        response = await service.query(query="ticket", language="en", limit=2, budget_ms=500)
        assert response["result"] == "matched" and response["card_ids"] == ["library/loan"]
        assert started.is_set() == room_for_refill
    finally:
        release.set()
        await service.stop()


@pytest.mark.parametrize(("disable", "exhaust_budget"), [
    ("pack", False), ("pack", True), ("entry", False), ("reenable_pending", False), ("library", True),
    ("disable_pending", False), ("disable_pending", True), ("refill_read_error", False),
])
async def test_refill_does_not_return_a_card_disabled_while_waiting(tmp_path, monkeypatch, disable, exhaust_budget):
    service = await _started(tmp_path)
    entered = threading.Event()
    resume = threading.Event()
    saving = threading.Event()
    finish_save = threading.Event()
    toggle = None
    try:
        monkeypatch.setattr(querying, "LEXICAL_CANDIDATES", 3)
        for pack, titles in [("catalog", [("Loan", "en"), ("Prêt", "fr")]), ("desk", [("Hours", "en")])]:
            await _import(service, _pack(pack, entries=[
                {"title": title, "terms": {"alias": ["ticket"]}, "content": f"{pack} reference material",
                 "tags": [f"translation:reference:{lang}"]} for title, lang in titles
            ]))
        refill = service._queries._fill_translation_slots

        def delayed(*args):
            entered.set()
            resume.wait(3)
            if disable == "refill_read_error":
                raise sqlite3.OperationalError("database is locked")
            return refill(*args)

        monkeypatch.setattr(service._queries, "_fill_translation_slots", delayed)
        query = asyncio.create_task(service.query(query="ticket", language="en", limit=3, budget_ms=750))
        assert await asyncio.to_thread(entered.wait, 2)
        if disable == "library":
            await service.set_enabled(False)
        elif disable == "disable_pending":
            save = service_module.save_registry

            def delayed_save(*args):
                saving.set()
                finish_save.wait(3)
                return save(*args)

            monkeypatch.setattr(service_module, "save_registry", delayed_save)
            toggle = asyncio.create_task(service.set_entry_disabled("catalog", "Loan", True))
            assert await asyncio.to_thread(saving.wait, 2)
        elif disable in ("entry", "reenable_pending"):
            await service.set_entry_disabled("catalog", "Loan", True)
            if disable == "reenable_pending":
                # Re-enabling writes the index before publishing the registry.
                await asyncio.to_thread(service._store.sync_disabled, "catalog", [])
        else:
            await service.set_pack_enabled("catalog", False)
        if not exhaust_budget:
            resume.set()
        result = await query
        if disable == "library":
            assert result["result"] == "miss" and not result["card_ids"] and not result["context"]
        else:
            assert result["result"] == "matched" and result["card_ids"] == ["desk/hours"]
            assert "desk reference material" in result["context"]
            assert "catalog reference material" not in result["context"]
    finally:
        resume.set()
        finish_save.set()
        if toggle is not None:
            await toggle
        await service.stop()


async def test_refill_advances_past_a_full_window_of_rejected_candidates(tmp_path, monkeypatch):
    service = await _started(tmp_path)
    try:
        monkeypatch.setattr(querying, "LEXICAL_CANDIDATES", 2)
        titles = ["Loan", "Prêt", "Desk", "Hours", "Returns"]
        await _import(service, _pack("library", entries=[
            {"title": title, "content": "paper notices" if i in (0, 1, 4) else "paper",
             "tags": [f"translation:renew:{lang}"] if lang else []}
            for i, (title, lang) in enumerate(zip(titles, ["en", "fr", "", "", ""]))
        ]))
        order = [service._store.get_entry("library", title).entry_id for title in titles]

        def ranked(query, *, pack_ids, limit, exclude_ids):
            return [], [i for i in order if i not in exclude_ids][:limit]

        monkeypatch.setattr(service._store, "lexical_candidates", ranked)
        found = await service.query(query="paper notices", language="en", limit=2)
        assert found["card_ids"] == ["library/loan", "library/returns"]
    finally:
        await service.stop()


def test_semantic_evidence_and_runner_up_are_scoped_to_distinct_topics():
    tags = [["translation:loan:en"], ["translation:loan:fr"], ["translation:desk:fr"]]
    entries = {i: StoredEntry(i, "library", str(i), {}, t, "", "", False) for i, t in enumerate(tags)}
    topics = TopicGroups(entries)

    def pick(scores, lexical=()):
        matches = [SemanticMatch(i, score, 0) for i, score in enumerate(scores)]
        hits = select_hits(
            "lend", entries=entries, usable=set(entries), exact_ids=[], lexical_ids=lexical,
            packs={"library": PackEvidence(PackThresholds(dual=0.7, semantic=0.8, lead=0.05, passage=0.5),
                                           lexical=lexical, leaders=matches)},
            scores={m.entry_id: m for m in matches},
            topics=topics, language="fr",
        )
        return [(hit.entry_id, hit.strength) for hit in hits]

    assert pick([0.91, 0.90, 0.80]) == [(1, 1)]
    assert pick([0.91, 0.90, 0.89]) == []
    assert pick([0.6, 0.75, 0.60], lexical=[0]) == [(1, 2)]


def test_independently_supported_second_topic_can_accompany_an_explicit_choice():
    entries = {
        i: StoredEntry(i, "library", title, {}, [f"translation:{topic}:{lang}"], "", "", False)
        for i, (title, topic, lang) in enumerate([
            ("Renew", "renew", "en"), ("Delivery", "delivery", "en"), ("Livraison", "delivery", "fr"),
        ])
    }
    matches = [SemanticMatch(i, score, 0) for i, score in [(0, 0.77), (2, 0.73), (1, 0.61)]]

    def pick(lexical):
        hits = select_hits(
            "my library account", entries=entries, usable=set(entries), exact_ids=[], lexical_ids=lexical,
            packs={"library": PackEvidence(PackThresholds(dual=0.7, semantic=0.85, lead=0.05, passage=0.5),
                                           lexical=lexical, leaders=matches)},
            scores={m.entry_id: m for m in matches}, explicit_ids=[0], language="en-US",
        )
        return [hit.entry_id for hit in hits]

    assert pick([0, 1]) == [0]
    assert pick([0, 2]) == [0, 2]


async def test_disabled_between_keyword_search_and_selection_leaves_the_window(tmp_path, monkeypatch):
    service = await _started(tmp_path)
    try:
        titles = [f"bulletin {i}" for i in range(PASSIVE_LEXICAL_TOP + 1)]
        await _import(service, _pack("library", entries=[
            {"title": title, "content": "Library bulletin", "terms": {"alias": ["bulletin"]}} for title in titles
        ]))
        await service.set_pack_auto_context("library", True)
        read = service._store.passive_entries

        def disable_before_read(ids, text):
            service._store.sync_disabled("library", titles[:-1])
            return read(ids, text)

        monkeypatch.setattr(service._store, "passive_entries", disable_before_read)
        select = querying.select_hits
        windows = []

        def record(text, **kwargs):
            for evidence in kwargs["packs"].values():
                windows.append([kwargs["entries"][i].title for i in evidence.lexical])
            return select(text, **kwargs)

        monkeypatch.setattr(querying, "select_hits", record)
        result = await service.turn_context(text="bulletin")
        assert result["knowledge"]["card_ids"] == [f"library/{titles[-1]}"]
        assert windows == [[titles[-1]]]
    finally:
        await service.stop()


@pytest.mark.parametrize("query,expected", [
    ("add a calendar rule", []),
    ("add an annotation to my calendar", [2]),
])
def test_shared_words_must_distinguish_the_topic_to_back_a_translation(query, expected):
    entries = {
        i: StoredEntry(i, "manual", title, {"recognition": [phrase]}, [f"translation:{topic}:{lang}"], "", "", False)
        for i, (title, phrase, topic, lang) in enumerate([
            ("Fields", "How do I add a field?", "fields", "en"),
            ("Notes", "How do I add a new annotation?", "notes", "en"),
            ("Notizen", "Wie füge ich eine Anmerkung hinzu?", "notes", "de"),
            ("Champs", "Comment créer un champ ?", "fields", "fr"),
        ])
    }
    leaders = [SemanticMatch(i, score, 0) for i, score in [(2, 0.77), (1, 0.62), (0, 0.51)]]
    evidence = PackEvidence(PackThresholds(dual=0.7, semantic=0.85, lead=0.05, passage=0.5),
                            lexical=[3, 1, 0], leaders=leaders)
    topics = TopicGroups(entries)
    hits = select_hits(query, entries=entries, usable=set(entries), exact_ids=[], lexical_ids=evidence.lexical,
                       packs={"manual": evidence}, scores={m.entry_id: m for m in leaders}, topics=topics)
    assert [hit.entry_id for hit in hits] == expected
    confirmation = recognition_candidate(query, entries, set(entries), leaders, evidence.lexical, topics, "en", 0.5, 0.05)
    assert confirmation == ((leaders[1], "How do I add a new annotation?") if expected else None)


def test_low_ranked_translation_cannot_confirm_a_topic_on_its_own():
    entries = {
        i: StoredEntry(i, "manual", title, {"recognition": ["How do I add a field?"]}, [f"translation:{topic}:{lang}"], "", "", False)
        for i, (title, topic, lang) in enumerate([
            ("Fields", "fields", "en"), ("Notes", "notes", "en"),
            *[(f"Other {i}", f"other-{i}", "en") for i in range(PASSIVE_LEXICAL_TOP - 2)],
            ("Notizen", "notes", "de"),
        ])
    }
    last = max(entries)
    leaders = [SemanticMatch(i, score, 0) for i, score in [(last, 0.77), (1, 0.62), (0, 0.51)]]
    scores = {m.entry_id: m for m in leaders}
    topics = TopicGroups(entries)
    text = "add a calendar rule"
    for ranked, expected in [(list(entries), False), ([0, last, *range(1, last)], True)]:
        evidence = PackEvidence(PackThresholds(dual=0.70, semantic=0.85, lead=0.05, passage=0.5),
                                lexical=ranked, leaders=leaders)
        hits = select_hits(text, entries=entries, usable=set(entries), exact_ids=[], lexical_ids=ranked,
                           packs={"manual": evidence}, scores=scores, topics=topics)
        assert bool(hits) == expected
        confirmation = recognition_candidate(text, entries, set(entries), leaders, ranked, topics, "de", 0.5, 0.05)
        assert bool(confirmation) == expected


def test_subject_alone_cannot_confirm_an_authored_question():
    entry = StoredEntry(1, "library", "Bicycle rental", {"recognition": ["How do I rent a bicycle?"]},
                        [], "", "", False)
    entries = {1: entry}
    match = SemanticMatch(1, 0.8, 0)

    def candidate(text):
        return recognition_candidate(text, entries, {1}, [match], [1], TopicGroups(entries), "en", 0.5, 0.02)

    assert candidate("Bicycle tire pressure") is None
    assert candidate("Can we rent a bicycle today?") == (match, "How do I rent a bicycle?")


def test_rare_passages_use_the_pack_threshold_before_choosing_a_translation():
    entries = {
        i: StoredEntry(i, pack, str(i), {}, [f"translation:desk:{lang}"], "", "", False)
        for i, (pack, lang) in enumerate([("library", "en"), ("library", "fr"), ("workshop", "fr")])
    }
    packs = {
        pack: PackEvidence(PackThresholds(dual=0.8, semantic=0.9, lead=0.05, passage=minimum))
        for pack, minimum in [("library", 0.6), ("workshop", 0.7)]
    }

    def pick(workshop_score):
        hits = select_hits(
            "opening hours", entries=entries, usable=set(entries), exact_ids=[], lexical_ids=[], packs=packs,
            scores={i: SemanticMatch(i, score, 0) for i, score in enumerate([0.67, 0.65, workshop_score])},
            passages={i: 2 for i in entries}, language="fr",
        )
        return [hit.entry_id for hit in hits]

    assert pick(0.69) == [1]
    assert pick(0.71) == [2, 1]


def test_ambiguous_or_missing_translation_metadata_keeps_cards_independent():
    tags = [[], ["translation:x"], ["translation:x:en", "translation:y:fr"], ["translation:x:en"]]
    entries = {i: StoredEntry(i, "guide", str(i), {}, t, "", "", False) for i, t in enumerate(tags)}
    assert TopicGroups(entries).representatives(entries, "fr") == list(entries)


def test_full_window_of_translations_cannot_hide_a_near_tied_runner_up():
    entries = {i: StoredEntry(i, "library", str(i), {}, ["translation:hours:fr"], "", "", False)
               for i in range(PASSIVE_PACK_LEADERS)}
    matches = [SemanticMatch(i, 0.90 - i * 0.001, 0) for i in entries]
    assert select_hits(
        "opening times", entries=entries, usable=set(entries), exact_ids=[], lexical_ids=[],
        packs={"library": PackEvidence(PackThresholds(dual=0.7, semantic=0.8, lead=0.05, passage=0.5),
                                       leaders=matches)},
        scores={m.entry_id: m for m in matches},
        topics=TopicGroups(entries),
    ) == []


async def test_imported_delivery_choices_use_a_whole_action_and_preserve_other_matches(tmp_path):
    service = await _started(tmp_path)
    try:
        common = {"content": "Manage paper notices for library loans."}
        await _import(service, _pack("library", entries=[
            {**common, "title": "Subscribe", "tags": ["match:choices:delivery:send me|deliver", "match:action:paper notices"]},
            {**common, "title": "Unsubscribe", "terms": {"recognition": ["Send me paper notices? No, stop delivery."]},
             "tags": ["match:choice:delivery:do not send me", "match:action:paper notices"]},
            {"title": "Loan desk hours", "content": "The loan desk opens at nine."},
        ]))
        await service.set_pack_auto_context("library", True)
        for query, expected in [
            ("Please send me paper notices each month.", ["subscribe"]),
            ("Please deliver paper notices.", ["subscribe"]),
            ("Delivered paper notices.", []),
            ("Please do not send me paper notices each month.", ["unsubscribe"]),
            ("Please do not send me digital copies of those paper notices.", []),
            ("Please do not send me. Paper notices are expensive.", []),
            ("My friend can resend me paper notices.", []),
            ("Please send me paper notices. What are the loan desk hours?", ["subscribe", "loan desk hours"]),
        ]:
            result = await service.turn_context(text=query)
            assert result["knowledge"]["card_ids"] == ["library/" + title for title in expected], query
        correction = "Send me paper notices? No, stop delivery."
        assert (await service.turn_context(text=correction))["knowledge"]["card_ids"] == ["library/unsubscribe"]
        assert not (await service.turn_context(text=correction, exclude_card_ids=["library/unsubscribe"]))["knowledge"]["card_ids"]
        await service.set_entry_disabled("library", "Unsubscribe", True)
        assert not (await service.turn_context(text=correction))["knowledge"]["card_ids"]
        assert not (await service.turn_context(text="Unsubscribe"))["knowledge"]["card_ids"]
        assert not (await service.turn_context(text="Please do not send me paper notices."))["knowledge"]["card_ids"]
        await service.set_entry_disabled("library", "Unsubscribe", False)
        carried = await service.turn_context(text="Please do not send me paper notices.",
                                            exclude_card_ids=["library/unsubscribe"])
        assert not carried["knowledge"]["card_ids"]
        # A reimport under the same pack id can remove those rules entirely.
        await service.remove_pack("library")
        await _import(service, _pack("library", entries=[
            {**common, "title": "Subscribe", "tags": ["match:choice:delivery:request", "match:action:paper notices"]},
        ]))
        await service.set_pack_auto_context("library", True)
        assert not (await service.turn_context(text="Please send me paper notices."))["knowledge"]["card_ids"]
        assert (await service.turn_context(text="Can I request paper notices?"))["knowledge"]["card_ids"] == [
            "library/subscribe"
        ]
        await service.set_pack_auto_context("library", False)
        assert not (await service.turn_context(text="Can I request paper notices?"))["knowledge"]["card_ids"]
    finally:
        await service.stop()


def test_choice_rules_handle_conflicting_requests_and_incomplete_metadata():
    assert choice_group(("match:choice:billing:enable",)) is None
    assert choice_group(("match:action:billing", "match:choice:x:enable", "match:choice:y:stop")) is None
    members = {
        7: ("match:choice:billing:enable", "match:action:auto renewal"),
        8: ("match:choice:billing:do not enable", "match:action:auto renewal"),
    }
    assert resolve_choices("how is auto renewal billed?", members, set()) == (set(), {7, 8})
    assert resolve_choices("do not enable auto renewal", members, set()) == ({8}, {7})
    assert resolve_choices("enable auto renewal here. do not enable auto renewal there.", members, set()) == ({7, 8}, set())
    assert resolve_choices("do not enable auto renewal", members, {7}) == ({7}, {8})

    assert resolve_choices("auto renewal", members, {7, 8}) == (set(), {7, 8})
    assert resolve_choices("do not enable auto renewal", members, {7, 8}) == ({8}, {7})

    members[7] += ("match:sentence-start",)
    assert resolve_choices("unsure whether to enable auto renewal", members, set()) == (set(), {7, 8})
    assert resolve_choices("ready? enable auto renewal", members, set()) == ({7}, {8})
    members[7] += ("match:unless-followed-by:later",)
    assert resolve_choices("enable auto renewal later", members, set()) == (set(), {7, 8})
    assert resolve_choices("enable auto renewal today", members, set()) == ({7}, {8})


@pytest.mark.parametrize("language", ["en", "fr"])
def test_recognition_prefers_language_only_among_editions_with_question_overlap(language):
    entries = {
        i: StoredEntry(i, "library", title, {"recognition": [phrase]}, [f"translation:hours:{locale}"], "", "", False)
        for i, (title, locale, phrase) in enumerate([
            ("Hours", "en", "When does the library open?"),
            ("Horaires", "fr", "Quand ouvre la bibliothèque ?"),
        ])
    }
    semantic = [SemanticMatch(1, 0.85, 0), SemanticMatch(0, 0.84, 0)]
    candidate = recognition_candidate(
        "library hours", entries, set(entries), semantic, [1], TopicGroups(entries), language, 0.5, 0.02,
    )
    assert candidate == (semantic[1], "When does the library open?")


def test_crossing_opposed_phrases_abstain_but_separate_requests_survive():
    members = {
        1: ("match:choice:delivery:enable", "match:action:digital notifications"),
        2: ("match:choice:delivery:notifications off", "match:action:digital"),
    }
    assert resolve_choices("enable digital notifications off", members, set()) == (set(), {1, 2})
    assert resolve_choices("enable digital notifications here, digital notifications off there", members, set()) == (
        {1, 2}, set(),
    )


async def test_authored_choice_prefix_needs_an_unambiguous_whole_name(tmp_path):
    service = await _started(tmp_path)
    try:
        await _import(service, _pack("library", entries=[
            {"title": "Subscribe", "terms": {"alias": ["Paper notices"], "recognition": ["Can I get mail?"]},
             "content": "Subscribe", "tags": ["match:action:paper notices", "match:choice:delivery:enable",
                                               "match:sentence-prefix:kindly"]},
            {"title": "Unsubscribe", "terms": {"alias": ["Paper notices"]}, "content": "Stop",
             "tags": ["match:action:paper notices", "match:choice:delivery:stop"]},
        ]))
        await service.set_pack_auto_context("library", True)
        for text, ids in [("Kindly, can I get mail?", ["library/subscribe"]), ("Kindly, paper notices?", []),
                          ("Unkindly, can I get mail?", []), ("Kindly, can I get mail? I'd like to stop paper notices.", ["library/unsubscribe"])]:
            assert (await service.turn_context(text=text))["knowledge"]["card_ids"] == ids
    finally:
        await service.stop()


def test_grouped_prefixes_are_literal_and_do_not_supply_search_keywords():
    tags = ("catalog", "match:sentence-prefix:foo|bar", "match:sentence-prefixes:could you | kindly ||",
            "match:lead-ins:hello|reader", "match:sentence-start", "match:action:paper notices", "match:choice:mail:stop")
    assert list(content_tags(tags)) == ["catalog"]
    for opening in ("foo|bar", "could you", "kindly"):
        assert prefixed_choice_names(f"{opening}, subscribe", {1: tags}) == {"subscribe": {1}}
    assert prefixed_choice_names("foo, subscribe", {1: tags}) == {}
    assert prefixed_choice_names("unkindly, subscribe", {1: tags}) == {}
    assert prefixed_choice_names("reader, kindly subscribe", {1: tags})["subscribe"] == {1}
    assert resolve_choices("reader, kindly stop paper notices", {1: tags}, set()) == ({1}, set())
    assert resolve_choices("later, kindly stop paper notices", {1: tags}, set()) == (set(), {1})


async def test_korean_polite_choice_name_keeps_the_authored_direction(tmp_path):
    service = await _started(tmp_path)
    try:
        await _import(service, _pack("archive", entries=[
            {"title": "저장", "terms": {"alias": ["자동 저장"]}, "content": "Save",
             "tags": ["match:action:자동 저장", "match:choice:save:켜기"]},
            {"title": "저장 중지", "terms": {"recognition": ["자동 저장은요?"]}, "content": "Stop",
             "tags": ["match:action:자동 저장", "match:choice:save:끄기"]},
        ]))
        await service.set_pack_auto_context("archive", True)
        for text, ids in [("자동 저장이요?", ["archive/저장"]), ("자동 저장은요?", ["archive/저장 중지"]),
                          ("반자동 저장이요?", [])]:
            assert (await service.turn_context(text=text))["knowledge"]["card_ids"] == ids
    finally:
        await service.stop()


def test_choice_matches_complete_korean_words_and_checks_suffix_after_longest_action():
    korean = {1: ("match:choice:save:켜기", "match:action:자동 저장")}
    assert resolve_choices("반자동 저장 켜기", korean, set()) == (set(), {1})
    assert resolve_choices("자동 저장 켜기", korean, set()) == ({1}, set())
    assert resolve_choices("자동 저장 켜기만", korean, set()) == (set(), {1})
    stem = {1: ("match:choice-stem:save:원하", "match:action:자동 저장을")}
    assert resolve_choices("자동 저장을 원하는데", stem, set()) == ({1}, set())
    assert resolve_choices("반자동 저장을 원하는데", stem, set()) == (set(), {1})
    chinese = {2: ("match:choice:screen:启用", "match:action:屏幕", "match:action:屏幕共享", "match:unless-followed-by:稍后")}
    assert resolve_choices("启用屏幕共享稍后", chinese, set()) == (set(), {2})
    assert resolve_choices("启用屏幕共享", chinese, set()) == ({2}, set())
    splits = {2: ("match:choice:screen:启用", "match:choice:screen:启用屏", "match:action:幕",
                  "match:action:屏幕共享", "match:unless-followed-by:稍后")}
    assert resolve_choices("启用屏幕共享稍后", splits, set()) == (set(), {2})


async def test_korean_name_with_particle_but_not_inside_a_compound(tmp_path):
    service = await _started(tmp_path)
    try:
        await _import(service, _pack("orchard", entries=[{"title": "사과", "content": "과일"}]))
        await service.set_pack_auto_context("orchard", True)
        for suffix in ("를", "요", "랑", "하고", "처럼", "에는", "은요", "는요", "이요", "문을"):
            text = f"사과{suffix} 어떻게 생각하나요?"
            ids = [] if suffix == "문을" else ["orchard/사과"]
            assert (await service.query(query=text))["card_ids"] == ids
            assert (await service.turn_context(text=text))["knowledge"]["card_ids"] == ids
    finally:
        await service.stop()


@pytest.mark.parametrize(("text", "expected"), [
    ("Enable paper notices", {"library/subscribe"}),
    ("Pause notices", {"library/unsubscribe", "desk/bulletin"}),
    ("Enable paper notices here. Stop paper notices there.", {"library/subscribe", "library/unsubscribe"}),
])
async def test_choice_precedes_locale_and_excludes_opposing_translations(tmp_path, text, expected):
    service = await _started(tmp_path)
    try:
        await _import(service, _pack("desk", entries=[
            {"title": "Bulletin", "content": "Other pack", "terms": {"alias": ["Pause notices"]},
             "tags": ["translation:subscribe:fr"]},
        ]))
        await _import(service, _pack("library", entries=[
            {"title": "Subscribe", "content": "Start", "tags": [
                "translation:subscribe:en", "match:action:paper notices", "match:choice:delivery:enable"]},
            {"title": "Abonnement", "content": "Start", "terms": {"alias": ["Enable paper notices", "Pause notices"]},
             "tags": ["translation:subscribe:fr"]},
            {"title": "Unsubscribe", "content": "Stop", "terms": {"recognition": ["Pause notices"]}, "tags": [
                "translation:unsubscribe:en", "match:action:paper notices", "match:choice:delivery:stop"]},
        ]))
        for pack in ("library", "desk"):
            await service.set_pack_auto_context(pack, True)
        result = await service.turn_context(text=text, language="fr")
        assert set(result["knowledge"]["card_ids"]) == expected
    finally:
        await service.stop()


@pytest.mark.parametrize(("requested", "preferred"), [
    ("zh", "zh-cn"), ("zh-Hans", "zh-cn"), ("zh-Hant", "zh-tw"),
    ("zh-HK", "zh-tw"), ("zh_MO", "zh-tw"), ("zh-Hans-HK", "zh-cn"),
])
def test_chinese_editions_prefer_the_requested_script_in_either_order(requested, preferred):
    entries = {i: StoredEntry(i, "library", lang, {}, [f"translation:notices:{lang}"], "", "", False)
               for i, lang in enumerate(("zh-cn", "zh-tw", "zh-hk"))}
    topics = TopicGroups(entries)
    for ranked in ([0, 1], [1, 0]):
        selected, = topics.representatives(ranked, requested)
        assert entries[selected].title == preferred
    assert topics.representatives([0, 1, 2], "zh-HK") == [2]


def test_locale_prefers_the_closest_explicitly_selected_translation():
    entries = {i: StoredEntry(i, "library", lang, {}, [f"translation:notices:{lang}"], "", "", False)
               for i, lang in enumerate(("en", "fr", "fr-ca"))}
    hits = select_hits(
        "notices", entries=entries, usable=set(entries), exact_ids=list(entries), lexical_ids=[], packs={}, scores={},
        explicit_ids=[0, 1], language="fr-CA",
    )
    assert [(hit.entry_id, hit.strength) for hit in hits] == [(1, 4)]


async def test_unmarked_translation_alone_nominates_its_choice_group(tmp_path):
    service = await _started(tmp_path)
    try:
        await _import(service, _pack("mail", entries=[
            {"title": "Subscribe", "content": "Begin", "tags": [
                "translation:on:en", "match:choice:mail:enable", "match:action:paper notices"]},
            {"title": "Unsubscribe", "content": "End", "tags": [
                "translation:off:en", "match:choice:mail:stop", "match:action:paper notices"]},
            {"title": "Abonnement", "content": "Début", "terms": {"alias": ["Stop paper notices", "Inscription"]},
             "tags": ["translation:on:fr"]},
        ]))
        await service.set_pack_auto_context("mail", True)
        for question, title in [("Stop paper notices", "unsubscribe"), ("Inscription", "abonnement")]:
            result = await service.turn_context(text=question, language="fr")
            assert result["knowledge"]["card_ids"] == [f"mail/{title}"]
    finally:
        await service.stop()


async def test_korean_lexical_coverage_requires_a_whole_word(tmp_path):
    service = await _started(tmp_path)
    try:
        await _import(service, _pack("orchard", entries=[{"title": "Fruit", "content": "복숭아"}]))
        assert (await service.query(query="복숭아"))["card_ids"] == ["orchard/fruit"]
        assert (await service.query(query="복숭아뼈"))["card_ids"] == []
        assert (await service.query(query="복숭아를"))["card_ids"] == ["orchard/fruit"]
        await _import(service, _pack("orchard", entries=[{"title": "Fruit", "content": "fresh 복숭아가 사과"}]))
        assert (await service.query(query="복숭아를"))["card_ids"] == ["orchard/fruit"]
        assert (await service.query(query="fresh 사랑"))["card_ids"] == []
    finally:
        await service.stop()
