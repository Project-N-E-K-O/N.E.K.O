"""Topic tags work for ordinary imported packs across both retrieval paths."""

import pytest

from services.knowledge.passive import PASSIVE_PACK_LEADERS, PackEvidence, PackThresholds, recognition_candidate, select_hits
from services.knowledge.retrieval import SemanticMatch
from services.knowledge.store import NAMED_CANDIDATES, StoredEntry
from services.knowledge.topics import TopicGroups, choice_group, resolve_choices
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
        await service.set_entry_disabled("library", "Emprunt", True)
        fallback = await service.turn_context(text="ticket", language="fr-CA")
        assert set(fallback[kind]["card_ids"]) == {"library/prêt", "workshop/rental"}
        assert (await service.query(query="translation"))["result"] == "miss"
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
        await _import(service, _pack("library", entries=[*editions, {**common, "title": "Returns"}]))
        await service.set_pack_auto_context("library", True)
        result = await service.turn_context(text="ticket", exclude_card_ids=["library/edition 0"])
        assert result["knowledge"]["card_ids"] == ["library/returns"]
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
        ])
    }
    leaders = [SemanticMatch(i, score, 0) for i, score in [(2, 0.77), (1, 0.62), (0, 0.51)]]
    evidence = PackEvidence(PackThresholds(dual=0.7, semantic=0.85, lead=0.05, passage=0.5),
                            lexical=[0, 1], leaders=leaders)
    topics = TopicGroups(entries)
    hits = select_hits(query, entries=entries, usable=set(entries), exact_ids=[], lexical_ids=evidence.lexical,
                       packs={"manual": evidence}, scores={m.entry_id: m for m in leaders}, topics=topics)
    assert [hit.entry_id for hit in hits] == expected
    confirmation = recognition_candidate(query, entries, set(entries), leaders, evidence.lexical, topics, "en", 0.5, 0.05)
    assert confirmation == ((leaders[1], "How do I add a new annotation?") if expected else None)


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
            {**common, "title": "Subscribe", "tags": ["match:choice:delivery:send me", "match:action:paper notices"]},
            {**common, "title": "Unsubscribe", "tags": ["match:choice:delivery:do not send me", "match:action:paper notices"]},
            {"title": "Loan desk hours", "content": "The loan desk opens at nine."},
        ]))
        await service.set_pack_auto_context("library", True)
        for query, expected in [
            ("Please send me paper notices each month.", ["subscribe"]),
            ("Please do not send me paper notices each month.", ["unsubscribe"]),
            ("Please do not send me digital copies of those paper notices.", []),
            ("Please do not send me. Paper notices are expensive.", []),
            ("My friend can resend me paper notices.", []),
            ("Please send me paper notices. What are the loan desk hours?", ["subscribe", "loan desk hours"]),
        ]:
            result = await service.turn_context(text=query)
            assert result["knowledge"]["card_ids"] == ["library/" + title for title in expected], query
        await service.set_entry_disabled("library", "Unsubscribe", True)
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
