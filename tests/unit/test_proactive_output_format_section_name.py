# -*- coding: utf-8 -*-
"""The phase-2 rule names an "output format" section below it; both variants must have one.

Every phase-2 template carries one shared rule sentence that sends the model to the
"output format" section *below* by name (see RULE_REFERENCES for each language). Two
variants fill that section: with side-effect channels (web / music / meme) it lists
source tags under a titled header; without them it only says "[PASS] or plain
text". The second variant used to have no title at all, in all eight languages, so
the rule pointed at a section that did not exist. Owner decision (2026-12-06): give
that variant the same title, leave the shared rule sentence alone.

The referenced names below are handwritten from the rule sentences, not read back
from the implementation, so a renamed title or a reworded rule turns this red.
"""
from __future__ import annotations

import pytest

from config.prompts import prompts_proactive as P

# lang -> (the rule's quoted reference as it appears in the template, the bare name)
RULE_REFERENCES = {
    "zh": ('按下方"输出格式"段落', "输出格式"),
    "zh-TW": ("照下面「輸出格式」那段", "輸出格式"),
    "en": ('follows the "Output format" section below', "Output format"),
    "ja": ("下の「出力形式」セクション", "出力形式"),
    "ko": ('아래 "출력 형식" 섹션', "출력 형식"),
    "ru": ("по разделу «Формат ответа» ниже", "Формат ответа"),
    "es": ('la sección "formato de salida" de abajo', "formato de salida"),
    "pt": ('a seção "formato de saída" abaixo', "formato de saída"),
}

# The two variants: no side-effect channel at all, and each side-effect channel alone.
VARIANTS = {
    "no_source_tag": dict(has_screen=False, has_web=False, has_music=False, has_meme=False),
    "screen_only_no_source_tag": dict(has_screen=True, has_web=False, has_music=False, has_meme=False),
    "web_tagged": dict(has_screen=False, has_web=True, has_music=False, has_meme=False),
    "music_tagged": dict(has_screen=True, has_web=False, has_music=True, has_meme=False),
    "meme_tagged": dict(has_screen=False, has_web=False, has_music=False, has_meme=True),
}


def test_reference_table_covers_every_phase2_template():
    assert set(RULE_REFERENCES) == set(P.PROACTIVE_GENERATE_PROMPTS)


@pytest.mark.parametrize("lang", sorted(RULE_REFERENCES))
def test_the_rule_still_points_at_the_section_by_this_name(lang):
    quoted, _name = RULE_REFERENCES[lang]
    template = P.PROACTIVE_GENERATE_PROMPTS[lang]
    assert template.count(quoted) == 1, (lang, quoted)
    # The section is filled in after the rule ("below").
    assert template.index(quoted) < template.index("{output_format_section}")


@pytest.mark.parametrize("variant", sorted(VARIANTS))
@pytest.mark.parametrize("lang", sorted(RULE_REFERENCES))
def test_output_format_section_opens_with_the_referenced_name(lang, variant):
    _quoted, name = RULE_REFERENCES[lang]
    _src, section = P.get_proactive_format_sections(lang=lang, **VARIANTS[variant])
    title = section.split("\n", 1)[0]
    assert name.casefold() in title.casefold(), (lang, variant, title)
    # The title is a heading, not the body: the [PASS] instruction comes after it.
    assert "[PASS]" not in title
    assert "[PASS]" in section


@pytest.mark.parametrize("lang", sorted(RULE_REFERENCES))
def test_both_variants_share_one_title(lang):
    titles = {
        P.get_proactive_format_sections(lang=lang, **flags)[1].split("\n", 1)[0]
        for flags in VARIANTS.values()
    }
    assert len(titles) == 1, (lang, titles)
