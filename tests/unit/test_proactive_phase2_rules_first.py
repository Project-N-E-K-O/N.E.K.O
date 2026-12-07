# -*- coding: utf-8 -*-
"""Phase 2's system prompt reads persona, then the fixed rules, then the blocks that change every round.

The fixed part (persona, decision rules, output format) now leads, so the
start of the prompt repeats from one round to the next and a provider's
prompt cache can reuse it; the offset where it ends travels with the system
message. These tests pin:

- the slot order of all eight templates, and the delimiter pair left untouched;
- the offset sitting right before the rules that depend on the round's material,
  so the text in front of it is the same for every mix of material;
- wording that says where another block is ("the activity state below") matching
  where that block really is;
- what goes on the wire: one plain system string for providers without
  request-body cache breakpoints, a split with one breakpoint for those with;
- Phase 2 (and only Phase 2) asking for that breakpoint, regeneration included;
- the messenger prompt keeping the rules whole when it has to cut;
- the reminder's two limits (lapses overnight; a due promise is still kept).

The expected wording below is handwritten from the templates, not read back
from the implementation.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from config.prompts import prompts_activity as A
from config.prompts import prompts_proactive as P
from main_logic.proactive_chat import generation, messenger
from main_logic.proactive_chat.generation import Phase2PromptContext
from tests.unit.test_proactive_messenger_switch import (
    _CHARACTER_DATA,
    _build_service_harness,
    _invoke_proactive,
)
from utils.llm_client import CACHE_STATIC_PREFIX_LEN_KEY, HumanMessage, SystemMessage
from utils.llm_client.factory import create_chat_llm
from utils.tokenize import count_tokens

LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
MASTER = _CHARACTER_DATA[0]

# Slots in the order the model must read them. The rules run up to and
# including {output_format_section}; the cache breakpoint sits before
# {source_instruction}.
FIXED_SLOTS = ["{character_prompt}", "{source_instruction}", "{output_format_section}"]
ROUND_SLOTS = [
    "{inner_thoughts}",
    "{memory_context}",
    "{recent_chats_section}",
    "{screen_section}",
    "{external_section}",
    "{music_section}",
    "{meme_section}",
    "{state_section}",
]
DECISION_OPEN = "======以下为向{master_name}进行搭话的决策方式======"
DECISION_CLOSE = "======以上为向{master_name}进行搭话的决策方式======"

# The one rule sentence that points at the activity state block, which now
# comes after the rules. Languages not listed name the block without saying
# where it is.
ACTIVITY_STATE_BELOW = {
    "zh": ('★ 下方"活动状态"列出', '上方"活动状态"'),
    "zh-TW": ("★ 下面「活動狀態」列出", "上面「活動狀態」"),
    "ja": ("★ 下の活動状態に", "上の活動状態"),
}
SCREENSHOT_BELOW_WORDS = {
    "zh": "下方",
    "zh-TW": "下面",
    "en": "below",
    "ja": "下に",
    "ko": "아래에",
    "ru": "Ниже",
    "es": "abajo",
    "pt": "abaixo",
}
# How each language's reminder says the two limits. The promise wording is the
# opening words of that language's promise cue (TOPIC_COMMITMENT_CUE_INTROS).
REMINDER_OVERNIGHT = {
    "zh": "也还没过夜",
    "zh-TW": "也還沒過夜",
    "en": "a night hasn't passed since",
    "ja": "まだ一晩経っていなければ",
    "ko": "아직 하룻밤이 지나지 않았다면",
    "ru": "с тех пор не прошла ночь",
    "es": "aún no ha pasado una noche desde entonces",
    "pt": "ainda não passou uma noite desde então",
}
REMINDER_PROMISE = {
    "zh": "答应过的事",
    "zh-TW": "答應過的事",
    "en": "promise coming due",
    "ja": "約束したこと",
    "ko": "약속한 일",
    "ru": "обещание, срок которого подходит",
    "es": "promesa que vence",
    "pt": "promessa vencendo",
}


def _context(**overrides) -> Phase2PromptContext:
    values = dict(
        music_playing_hint="",
        character_prompt="PERSONA-TEXT",
        inner_thoughts="INNER-TEXT",
        state_section="STATE-TEXT",
        memory_context="MEMORY-TEXT",
        recent_chats_section="RECENT-TEXT",
        screen_section="SCREEN-TEXT",
        external_section="EXTERNAL-TEXT",
        music_section="",
        meme_section="",
        source_instruction="\n- SOURCE-RULE",
        output_format_section="FORMAT-TEXT",
    )
    values.update(overrides)
    return Phase2PromptContext(**values)


def test_tables_cover_every_language():
    assert set(P.PROACTIVE_GENERATE_PROMPTS) == set(LANGS)
    assert set(P.PROACTIVE_PHASE2_BEGIN_REMINDER) == set(LANGS)
    assert set(SCREENSHOT_BELOW_WORDS) == set(LANGS)
    assert set(REMINDER_OVERNIGHT) == set(LANGS) == set(REMINDER_PROMISE)


@pytest.mark.parametrize("lang", LANGS)
def test_template_slots_read_persona_rules_then_round_blocks(lang):
    template = P.PROACTIVE_GENERATE_PROMPTS[lang]
    order = FIXED_SLOTS[:1] + [DECISION_OPEN] + FIXED_SLOTS[1:2] + [DECISION_CLOSE] + FIXED_SLOTS[2:] + ROUND_SLOTS
    positions = []
    for piece in order:
        assert template.count(piece) == 1, (lang, piece)
        positions.append(template.index(piece))
    assert positions == sorted(positions), (lang, list(zip(order, positions)))
    # nothing fixed is left behind the round blocks
    assert template.endswith("{state_section}"), lang


@pytest.mark.parametrize("lang", LANGS)
def test_static_prefix_ends_right_before_the_material_dependent_rules(lang):
    text = _context().render(proactive_lang=lang, master_name=MASTER)
    split = text.static_prefix_len
    assert isinstance(split, int) and 0 < split < len(text)
    fixed, rest = text[:split], text[split:]
    # persona and the decision rules are in front of the breakpoint ...
    for marker in ("PERSONA-TEXT", DECISION_OPEN.format(master_name=MASTER)):
        assert marker in fixed, (lang, marker)
    # ... the rules written for this round's material come right after it ...
    assert rest.startswith("\n- SOURCE-RULE"), (lang, rest[:60])
    for marker in ("- SOURCE-RULE", DECISION_CLOSE.format(master_name=MASTER), "FORMAT-TEXT"):
        assert marker not in fixed, (lang, marker)
    # ... and the breakpoint is still ahead of every round block
    for marker in ("INNER-TEXT", "MEMORY-TEXT", "RECENT-TEXT", "SCREEN-TEXT", "EXTERNAL-TEXT", "STATE-TEXT"):
        assert marker not in fixed, (lang, marker)
        assert rest.index("FORMAT-TEXT") < rest.index(marker), (lang, marker)


@pytest.mark.parametrize("lang", LANGS)
def test_render_parts_are_head_material_rules_and_round_blocks(lang):
    context = _context()
    head, material_rules, rounds = context.render_parts(proactive_lang=lang, master_name=MASTER)
    text = context.render(proactive_lang=lang, master_name=MASTER)
    assert head + material_rules + rounds == text
    assert len(head) == text.static_prefix_len
    assert material_rules.startswith("\n- SOURCE-RULE") and material_rules.endswith("FORMAT-TEXT"), lang
    assert rounds.lstrip("\n").split("\n", 1)[1].startswith("INNER-TEXT"), lang


_MATERIAL_MIXES = [
    dict(has_screen=s, has_web=w, has_music=m, has_meme=e)
    for s in (False, True) for w in (False, True) for m in (False, True) for e in (False, True)
]


@pytest.mark.parametrize("lang", LANGS)
def test_text_before_the_breakpoint_is_the_same_for_every_mix_of_material(lang):
    # Real source instructions and output formats, and the music / meme rule
    # lines the template adds when those sections are present.
    heads = set()
    for mix in _MATERIAL_MIXES:
        source_instruction, format_section = P.get_proactive_format_sections(lang=lang, **mix)
        text = _context(
            source_instruction=source_instruction,
            output_format_section=format_section,
            screen_section="SCREEN-TEXT" if mix["has_screen"] else "",
            external_section="EXTERNAL-TEXT" if mix["has_web"] else "",
            music_section="MUSIC-TEXT" if mix["has_music"] else "",
            meme_section="MEME-TEXT" if mix["has_meme"] else "",
        ).render(proactive_lang=lang, master_name=MASTER)
        heads.add(text[: text.static_prefix_len])
        assert format_section in text[text.static_prefix_len:], (lang, mix)
    assert len(heads) == 1, (lang, len(heads))


def test_music_playing_hint_stays_out_of_the_fixed_head():
    text = _context(music_playing_hint="HINT-TEXT").render(proactive_lang="zh", master_name=MASTER)
    assert text.endswith("HINT-TEXT")
    assert "HINT-TEXT" not in text[: text.static_prefix_len]


@pytest.mark.parametrize("lang", LANGS)
def test_fixed_head_is_identical_when_only_round_blocks_change(lang):
    first = _context().render(proactive_lang=lang, master_name=MASTER)
    second = _context(
        inner_thoughts="OTHER-INNER", memory_context="OTHER-MEMORY", state_section="",
        recent_chats_section="", screen_section="", external_section="OTHER-EXTERNAL",
    ).render(proactive_lang=lang, master_name=MASTER)
    assert first.static_prefix_len == second.static_prefix_len
    assert first[: first.static_prefix_len] == second[: second.static_prefix_len]


@pytest.mark.parametrize("lang", sorted(ACTIVITY_STATE_BELOW))
def test_rule_pointing_at_the_activity_state_says_below_and_it_is_below(lang):
    new, old = ACTIVITY_STATE_BELOW[lang]
    template = P.PROACTIVE_GENERATE_PROMPTS[lang]
    assert template.count(new) == 1, lang
    assert old not in template, lang
    assert template.index(new) < template.index("{state_section}"), lang


@pytest.mark.parametrize("lang", sorted(set(LANGS) - set(ACTIVITY_STATE_BELOW)))
def test_other_languages_name_the_activity_state_without_a_direction(lang):
    # The second ★ rule is the one about the activity state; "above" in it may
    # only refer to the do-not-disturb rule right before it, which still is above.
    template = P.PROACTIVE_GENERATE_PROMPTS[lang]
    stars = [line for line in template.splitlines() if line.startswith("★")]
    assert len(stars) == 2, lang
    for word in ("below", "아래", "ниже", "abajo", "abaixo"):
        assert word not in stars[1].lower(), (lang, word)


@pytest.mark.parametrize("lang", LANGS)
def test_screenshot_hint_says_below_and_the_screenshot_follows_the_system_prompt(lang):
    hint = P.SCREEN_IMG_HINT[lang]
    assert SCREENSHOT_BELOW_WORDS[lang] in hint, lang
    # the hint is rendered inside the screen section, i.e. in the system prompt;
    # the image itself is sent in the user turn after it
    assert P.PROACTIVE_GENERATE_PROMPTS[lang].count("{screen_section}") == 1


def test_system_message_carries_the_offset_only_when_the_text_has_one():
    text = _context().render(proactive_lang="zh", master_name=MASTER)
    marked = generation._phase2_system_message(text)
    assert isinstance(marked, SystemMessage)
    assert type(marked.content) is str and marked.content == str(text)
    assert marked.metadata == {CACHE_STATIC_PREFIX_LEN_KEY: text.static_prefix_len}
    plain = generation._phase2_system_message("no offset here")
    assert plain.metadata == {} and plain.content == "no offset here"


@pytest.mark.parametrize(
    ("model", "endpoint_url"),
    [
        ("free-model", "https://www.lanlan.tech/text/v1"),
        ("free-model", "https://www.lanlan.app/text/v1"),
        ("deepseek-chat", "https://api.deepseek.com/v1"),
        ("some-local-model", "http://127.0.0.1:11434/v1"),
    ],
)
def test_wire_is_one_plain_system_string_where_body_breakpoints_are_unsupported(model, endpoint_url):
    text = _context().render(proactive_lang="zh", master_name=MASTER)
    messages = [generation._phase2_system_message(text), HumanMessage(content="USER-TURN")]
    client = create_chat_llm(
        model, endpoint_url, "sk-test", streaming=True, explicit_cache=True, cache_conversation=False
    )
    wire = client._params(messages, stream=True)["messages"]
    assert wire == [
        {"role": "system", "content": str(text)},
        {"role": "user", "content": "USER-TURN"},
    ]


def test_wire_splits_at_the_offset_with_one_breakpoint_where_supported():
    text = _context().render(proactive_lang="zh", master_name=MASTER)
    split = text.static_prefix_len
    messages = [generation._phase2_system_message(text), HumanMessage(content="USER-TURN")]
    client = create_chat_llm(
        "qwen3.8-flash",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "sk-test",
        streaming=True,
        explicit_cache=True,
        cache_conversation=False,
        # The provider is given explicitly (as a Qwen slot passes it), never guessed from the address.
        api_protocol="qwen",
    )
    wire = client._params(messages, stream=True)["messages"]
    assert [m["role"] for m in wire] == ["system", "system", "user"]
    assert wire[0]["content"] == [
        {"type": "text", "text": str(text)[:split], "cache_control": {"type": "ephemeral"}}
    ]
    # the round blocks and the user turn carry no breakpoint
    assert wire[1] == {"role": "system", "content": str(text)[split:]}
    assert wire[2] == {"role": "user", "content": "USER-TURN"}


@pytest.mark.asyncio
async def test_phase2_request_marks_the_rules_end_and_asks_for_one_breakpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _build_service_harness(monkeypatch, tmp_path, agent_enabled=False)
    harness.mgr.user_language = "zh-CN"

    result = await _invoke_proactive(harness)

    assert result.body["action"] == "chat"
    system, _human = harness.seen_legacy_messages[0]
    text = str(system.content)
    split = system.metadata[CACHE_STATIC_PREFIX_LEN_KEY]
    # the offset sits right before the source instructions the service rendered
    # for this round's material; the output format follows it, still ahead of
    # the round blocks
    source_instruction, format_section = P.get_proactive_format_sections(
        has_screen=False, has_web=True, has_music=False, has_meme=False, lang="zh"
    )
    assert source_instruction and text[split:].startswith(source_instruction), text[split: split + 80]
    assert DECISION_OPEN.format(master_name=MASTER) in text[:split]
    assert format_section not in text[:split]
    assert "======以下为活动状态======" not in text[:split]
    assert text.index(format_section) < text.index("======以下为活动状态======")
    create = generation.create_chat_llm_async
    assert create.await_count == 1
    assert create.await_args.kwargs["explicit_cache"] is True
    assert create.await_args.kwargs["cache_conversation"] is False


@pytest.mark.asyncio
async def test_format_rescue_regeneration_reuses_the_marked_system_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # No source tag where one is required: the stream is retried once with the
    # same system message plus a fix-up user turn.
    harness = _build_service_harness(
        monkeypatch, tmp_path, agent_enabled=False, legacy_chunks=["An untagged first line.\n", "More text."]
    )
    harness.mgr.user_language = "zh-CN"

    await _invoke_proactive(harness)

    create = generation.create_chat_llm_async
    assert create.await_count >= 2, "the format rescue request was not made"
    for call in create.await_args_list:
        assert call.kwargs["explicit_cache"] is True
        assert call.kwargs["cache_conversation"] is False
    first_system = harness.seen_legacy_messages[0][0]
    assert CACHE_STATIC_PREFIX_LEN_KEY in first_system.metadata
    for seen in harness.seen_legacy_messages[1:]:
        assert seen[0] is first_system


@pytest.mark.asyncio
async def test_other_proactive_callers_do_not_ask_for_a_breakpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict] = []

    async def fake_create(*_args, **kwargs):
        seen.append(kwargs)
        return object()

    monkeypatch.setattr(generation, "create_chat_llm_async", fake_create)
    config = generation.ProactiveModelConfig(
        conversation_model="m", conversation_base_url="http://127.0.0.1:9/v1",
        conversation_api_key="k", conversation_provider_type=None,
    )
    await generation._make_proactive_llm(config)
    await generation._make_proactive_llm(config, cache_static_prefix=True)
    assert "explicit_cache" not in seen[0] and "cache_conversation" not in seen[0]
    assert seen[1]["explicit_cache"] is True and seen[1]["cache_conversation"] is False


def test_messenger_prompt_is_unchanged_when_nothing_needs_cutting():
    context = _context()
    prompt = messenger.build_messenger_prompt_text(
        prompt_context=context, fallback_system_prompt="", proactive_lang="zh",
        master_name=MASTER, human_text="TRIGGER", privacy_mode=False,
    )
    rendered = Phase2PromptContext(
        **{**{f: getattr(context, f) for f in context.__dataclass_fields__}, "character_prompt": ""}
    ).render(proactive_lang="zh", master_name=MASTER)
    assert prompt == f"{rendered.strip()}\n\nTRIGGER"


@pytest.mark.parametrize("lang", ["ja", "ru"])
def test_messenger_prompt_keeps_the_rules_whole_when_it_has_to_cut(lang, monkeypatch: pytest.MonkeyPatch):
    # Real rules with every channel on, under a cap small enough that they are
    # longer than the 30% head a plain head+tail cut of the whole prompt would
    # keep: cutting the whole prompt would lose the end of the rules (the
    # output format).
    monkeypatch.setattr(messenger, "PROACTIVE_MESSENGER_PROMPT_MAX_TOKENS", 2000)
    source_instruction, format_section = P.get_proactive_format_sections(
        has_screen=True, has_web=True, has_music=True, has_meme=True, lang=lang
    )
    filler = "記憶の一文です。" * 4000
    context = _context(
        memory_context=filler, music_section="MUSIC-TEXT", meme_section="MEME-TEXT",
        source_instruction=source_instruction, output_format_section=format_section,
    )
    prompt = messenger.build_messenger_prompt_text(
        prompt_context=context, fallback_system_prompt="", proactive_lang=lang,
        master_name=MASTER, human_text="TRIGGER", privacy_mode=False,
    )
    cap = messenger.PROACTIVE_MESSENGER_PROMPT_MAX_TOKENS
    assert count_tokens(filler) > cap
    rules_only = Phase2PromptContext(
        **{**{f: getattr(context, f) for f in context.__dataclass_fields__}, "character_prompt": ""}
    ).render(proactive_lang=lang, master_name=MASTER)
    # all the rules, through the end of the output format (past the cache breakpoint)
    rules = rules_only[: rules_only.index(format_section) + len(format_section)].strip()
    assert cap * 3 // 10 < count_tokens(rules) < cap, "the case must have rules longer than a 30% head"
    assert prompt.startswith(rules)
    assert format_section.strip() in prompt and DECISION_CLOSE.format(master_name=MASTER) in prompt
    assert prompt.endswith("TRIGGER")
    assert "STATE-TEXT" in prompt  # the tail of the round blocks survives next to the trigger
    assert count_tokens(prompt) <= messenger.PROACTIVE_MESSENGER_PROMPT_MAX_TOKENS


@pytest.mark.parametrize("lang", LANGS)
def test_reminder_keeps_pass_and_name_and_states_both_limits(lang):
    text = P.PROACTIVE_PHASE2_BEGIN_REMINDER[lang]
    assert "[PASS]" in text and "{master}" in text, lang
    overnight, promise = REMINDER_OVERNIGHT[lang], REMINDER_PROMISE[lang]
    assert text.count(overnight) == 1, lang
    assert text.count(promise) == 1, lang
    # do-not-disturb with its time limit first, then [PASS], then the promise exception
    assert text.index(overnight) < text.index("[PASS]") < text.index(promise), lang
    # the promise is called what the promise cue calls it
    intro = A.TOPIC_COMMITMENT_CUE_INTROS[lang]
    assert promise.casefold() in intro.casefold(), (lang, intro)
