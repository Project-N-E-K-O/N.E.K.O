"""Confirm semantic mutations against the same role and live targets as the offers."""

from importlib import import_module
from types import SimpleNamespace

import pytest

from main_logic.hobby_ledger import PreferenceView
from main_logic.role_runtime import install_game, intent_game, intent_review, intent_routing, settings
from main_logic.role_runtime.intent_policy import confirmation

pytestmark = pytest.mark.unit


@pytest.fixture
def scene(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setattr(settings, "browser_extension", lambda: "a" * 32)
    note = SimpleNamespace(body="book-private-99", dismissed=False, reminder=None, on_stuck=True,
                           stuck_id="reservation-1", current=lambda desk: True, last_hint=None, identity=object())
    timer = SimpleNamespace(bookmark=note, interval=lambda: None,
                            read=lambda: SimpleNamespace(phase="seated", remaining_s=None))
    desk = SimpleNamespace(mode="work", timer=timer, revision=1, quiet=False, _work_input=None,
                           can_leave_work=lambda: timer.bookmark is None,
                           input_for=lambda turn: object())
    goal = SimpleNamespace(stage=2, target=3, pending=True, work_id="draft", version=1)
    draft = SimpleNamespace(kind="cover", goal=goal, complete=False, budget=SimpleNamespace(minutes=10, revision="v1"))
    studio = SimpleNamespace(desk=desk, _closed=False, writing=False, preference_version=object(),
                             shown_cover=lambda turn: None,
                             preference_view=lambda: PreferenceView({}, None),
                             last_cover_state=lambda: (None, None), settled_draft=lambda: draft)
    stage = SimpleNamespace(life=studio, bind=object, can_follow=lambda work: False)
    view = SimpleNamespace(selection=1, reader=lambda *args, **kw: lambda: "seen")
    reviews = SimpleNamespace(input_epoch=object(), resolvers={"appointment": object(), "stage_time": object()},
                              selected=lambda turn: SimpleNamespace(purpose="appointment"), last=object(),
                              valid=lambda item: True, last_question=lambda purpose: None)
    monkeypatch.setattr(intent_review.stage_time, "issue", lambda *args, **kw: object())
    games = SimpleNamespace(ingress=None, guess=SimpleNamespace(conflict=True, scene="round1"),
                            handbook=SimpleNamespace(shown=None, target=lambda *args: (1, (), "mark", None, None, "open")))
    match = {"game_type": "badminton", "_route_activation_id": "round1", "last_state": {}}
    monkeypatch.setattr(install_game, "_live", lambda _: match or None)
    monkeypatch.setattr(install_game, "_score", lambda *args, **kw: True)
    monkeypatch.setattr(intent_game.game_issue, "from_game", lambda _: object())
    components = dict(work=desk, stage=stage, life=studio, games=games, reviews=reviews, viewing=view)
    manager = SimpleNamespace(user_language="zh-CN", lanlan_name="Yui", websocket=object(), session=object())
    owner = SimpleNamespace(manager=manager, component=components.get)
    turn = SimpleNamespace(current=lambda: True, owner=owner, revision=1, source="text",
                           can_read_advice=True, text="input-private-09")
    return SimpleNamespace(turn=turn, desk=desk, note=note, match=match, draft=draft, games=games, studio=studio)


def test_life_read_targets_preserve_group_order_without_duplicates(scene):
    from main_logic import desk_intent
    from main_logic.role_runtime import intent_life

    offer = intent_life.capture(scene.turn)
    targets = offer.slots["life_read"]["target"].removeprefix("one of ").split("|")
    assert targets == [
        "cover_titles", "journal_titles", "cover_palettes", "progress", "preferences", "skills",
        *sorted(desk_intent.SHOW_INTENTS),
    ]
    assert len(targets) == len(set(targets))


def test_all_seven_domains_expose_known_actions(scene):
    """Collect production offer names, including mutually exclusive state branches."""
    turn = scene.turn
    routes = {key: import_module(f"main_logic.role_runtime.intent_{key}") for key in intent_routing._DOMAINS}
    seen = set()

    def check(name, arguments=None, confirms=()):
        offer = routes[name].capture(turn)
        assert offer
        seen.add(name)
        for action in offer.options:
            args = (arguments or {}).get(action, {})
            if action in confirms:
                assert confirmation(turn, action, args)
            else:
                assert confirmation(turn, action, args) is None

    check("bookmark", {"bookmark_hint": {"operation": "hint"}, "bookmark_reminder": {"operation": "cancel"}},
          {"bookmark_reminder", "bookmark_clear"})
    scene.desk.timer.bookmark = None
    check("bookmark", {"bookmark_save": {"fragment": "private"}})
    stage_args = {"stage_read": {"kind": "current"}, "stage_compare": {"scope": "ask"},
                  "stage_budget": {"op": "set", "minutes": 7}}
    check("stage", stage_args, {"stage_budget", "stage_cancel"})
    scene.draft.goal.pending = False
    check("stage", stage_args, {"stage_adopt"})
    scene.studio.shown_cover = lambda turn: SimpleNamespace(previous=None, draft=None, palette="blue")
    check("life", {"life_read": {"target": "progress"}, "life_choose": {"kind": "cover"},
                   "life_prefer": {"scope": "future", "field": "cover_title", "value": "clear"},
                   "life_feedback": {"palette": "same"}}, {"life_prefer"})
    check("viewing")
    assert set(intent_review.REVIEW_KINDS) >= {"facts", "remaining", "strategy", "concern", "decline", "plan"}
    for kind in intent_review.REVIEW_KINDS:
        check("review", {"review_stage": {"kind": kind}, "review_time": {"minutes": 10, "leave_in": 8}})
    fields = {"work_length": {"length": "default"}, "work_timer": {"operation": "focus", "duration_s": 600},
              "work_feedback": {"length": "brief"}}
    check("work", fields, {"work_length"})
    scene.desk.mode = "leisure"
    target = SimpleNamespace(current=lambda _: True)
    scene.desk._work_input = target
    check("work", fields, {"work_length"})
    game = {"game_hints": {"choice": "pause"}, "game_guide": {"topic": "light"},
            "game_book": {"operation": "open"}}
    check("game", game)
    scene.match["game_type"] = "drawing_guess"
    check("game", game)
    scene.match.clear()
    check("game")
    assert seen == set(intent_routing._DOMAINS)


@pytest.mark.parametrize("language", ["en", "ja", "ko", "zh-CN", "zh-TW", "es", "pt", "ru"])
def test_confirmations_are_specific_localized_and_read_only(scene, language):
    turn = scene.turn
    turn.owner.manager.user_language = language
    questions = []

    def ask(action, **args):
        text = confirmation(turn, action, args)
        assert text and len(text) <= 512 and "{" not in text and "private" not in text
        assert confirmation(turn, action, args) == text
        questions.append(text)
        return text

    ask("bookmark_clear")
    for op in ("cancel", "cancel-stuck", "dismiss"):
        ask("bookmark_reminder", operation=op)
    assert scene.note.body and scene.note.on_stuck and not scene.note.dismissed
    ask("stage_cancel")
    assert "7" in ask("stage_budget", op="set", minutes=7)
    ask("stage_budget", op="clear")
    for value in ("brief", "natural", "expanded", "default"):
        ask("work_length", length=value)
    for value in ("disable", "default"):
        ask("game_hints", choice=value)
    ask("game_book", operation="save")
    scene.games.handbook.target = lambda *args: (1, (), "mark", None, None, "read")
    ask("game_book", operation="forget")
    for field, value in (("palette", "blue"), ("cover_title", "gentle"), ("cover_style", "playful"),
                         ("favorite", "journal"), ("journal_style", "gentle")):
        ask("life_prefer", scope="future", field=field, value=value)
        ask("life_prefer", scope="future", field=field, value="clear")
    ask("life_prefer", scope="once", field="palette", value="clear")
    scene.studio.shown_cover = lambda turn: SimpleNamespace(previous="mint", draft=None, palette="blue")
    ask("life_feedback", palette="same", future_title="gentle")
    assert len(questions) == len(set(questions))


@pytest.mark.parametrize("state, confirm", [
    ((None, None), False), (("blue", None), True), ((None, "unfinished"), True), (None, True),
])
def test_single_cover_color_protects_existing_settings_and_drafts(scene, state, confirm):
    scene.studio.last_cover_state = lambda: state
    result = confirmation(scene.turn, "life_prefer", {"scope": "once", "field": "palette", "value": "mint"})
    assert bool(result) is confirm


@pytest.mark.parametrize("action,args", [
    ("unknown", {}), ("work_length", {"length": "raw"}), ("bookmark_clear", {"confirm": True}),
    ("bookmark_reminder", {"operation": "erase"}), ("life_feedback", {"palette": "blue"}),
    ("life_prefer", {"scope": "future", "field": "style", "value": "clear"}),
    ("game_book", {"operation": "forget"}), ("game_hints", {"choice": "other"}),
    ("stage_budget", {"op": "set", "minutes": True}), ("stage_compare", {"scope": "cancel"}),
])
def test_unknown_or_stale_mutations_fail_closed(scene, action, args):
    with pytest.raises(ValueError):
        confirmation(scene.turn, action, args)
