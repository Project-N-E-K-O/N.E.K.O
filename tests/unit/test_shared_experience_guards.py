# -*- coding: utf-8 -*-
"""Guards around the shared-experience store: who may read it, where its file travels, what the prompts say.

Each check here stands for a decision that a later change could undo without
any other test noticing: cards must never reach reflection, persona or the
evidence pipeline; the active file is cloud-saved while cold cards and the
phone-sync protocol are not; every prompt language carries the same rules.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from config.experience_settings import EXPERIENCE_OPS_PER_COMPRESS_MAX

from config.prompts import prompts_memory as prompts
from config.prompts.prompts_visit import find_visit_forbidden_terms
from memory.experiences import EXPERIENCE_COLD_DIRNAME, EXPERIENCES_FILENAME
from scripts.source_words import may_name

ROOT = Path(__file__).resolve().parents[2]
LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")

# ── who may read the cards ─────────────────────────────────────────────

# Every module that imports memory.experiences, and why it may.
EXPERIENCE_READERS = {
    "memory/recent.py": "writes the cards a committed compression produced",
    "memory/hybrid_recall.py": "recall pools (the tool, recall by time, passive turn context)",
    "memory/turn_context.py": "title normalization for the passive pick",
    "memory/embedding_worker.py": "no import; listed so a future one is a decision",
    "memory/analytics/export.py": "the user's own file export",
    "app/memory_server/runtime.py": "builds the store",
    "app/memory_server/experience_routes.py": "the structured channels",
    "app/memory_server/legacy_ingame_cleanup.py": "historical game cards from legacy in-game cleanup and restore",
}


def _imports_experiences(text: str, relative: str = "module.py") -> bool:
    """Whether the source at ``relative`` (a path from the repository root) imports memory.experiences."""
    if not may_name(text, "experiences") and "experiences" not in relative:
        # The name is in the import, or in the path a bare "from . import x" resolves against.
        return False
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return False
    package = relative.split("/")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                # "from ..experiences import x" inside memory/facts/ is memory.experiences.
                base = package[:len(package) - (node.level - 1)] if node.level - 1 <= len(package) else []
                module = ".".join([*base, module] if module else base)
            if module == "memory.experiences":
                return True
            if module == "memory" and any(item.name == "experiences" for item in node.names):
                return True
        elif isinstance(node, ast.Import):
            if any(item.name == "memory.experiences" for item in node.names):
                return True
    return False


def _sources():
    for path in ROOT.rglob("*.py"):
        relative = path.relative_to(ROOT).as_posix()
        top = relative.split("/", 1)[0]
        if top in {"tests", ".venv", "venv", "node_modules", "build", "dist"} or top.startswith("."):
            continue
        yield relative, path.read_text(encoding="utf-8", errors="replace")


def test_only_listed_modules_read_the_cards():
    found = {relative for relative, text in _sources()
             if relative != "memory/experiences.py" and _imports_experiences(text, relative)}
    assert found - set(EXPERIENCE_READERS) == set(), (
        "a new module reads shared experiences. Cards must never feed reflection, persona, the "
        "evidence pipeline or the system prompt; if this reader is none of those, add it to "
        "EXPERIENCE_READERS with the reason."
    )


def test_the_reader_guard_sees_every_way_of_importing():
    for source in (
        "from memory.experiences import ExperienceStore",
        "from memory import experiences",
        "import memory.experiences as cards",
        "def f():\n    from memory.experiences import normalize_title\n",
    ):
        assert _imports_experiences(source), source
    assert not _imports_experiences("from memory import facts\nexperiences = []")
    # Relative imports are resolved against where the file sits.
    assert _imports_experiences("from ..experiences import read_cards", "memory/facts/extraction.py")
    assert _imports_experiences("from .experiences import read_cards", "memory/recent.py")
    assert _imports_experiences("from . import experiences", "memory/recent.py")
    assert _imports_experiences("from .. import experiences", "memory/facts/extraction.py")
    assert not _imports_experiences("from .experiences import x", "plugin/some/module.py")
    assert not _imports_experiences("from ..facts import x", "memory/facts/extraction.py")
    sources = dict(_sources())
    assert _imports_experiences(sources["memory/recent.py"]) and _imports_experiences(sources["memory/hybrid_recall.py"])


@pytest.mark.parametrize("relative", [
    "memory/reflection", "memory/_reflection", "memory/persona", "memory/facts", "memory/introspection.py",
    "memory/refine.py", "memory/evidence.py", "memory/evidence_handlers.py", "memory/long_term_sync.py",
    "memory/pinned_facts.py",
])
def test_reflection_persona_and_evidence_code_never_names_the_card_file(relative):
    target = ROOT / relative
    files = [target] if target.is_file() else sorted(target.rglob("*.py"))
    assert files, relative
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        assert EXPERIENCES_FILENAME not in text and "ExperienceStore" not in text, path.relative_to(ROOT)


# ── where the file travels ─────────────────────────────────────────────


def test_the_active_file_is_cloud_saved_and_cold_cards_are_not():
    from utils.cloudsave_runtime import MANAGED_MEMORY_FILENAMES

    assert EXPERIENCES_FILENAME in MANAGED_MEMORY_FILENAMES
    assert not any(str(name).startswith(EXPERIENCE_COLD_DIRNAME) for name in MANAGED_MEMORY_FILENAMES)


def test_cold_cards_are_not_a_cold_store_kind():
    """Registering the directory with cold_store would put its shards into the long-term sync snapshot."""
    from memory import cold_store

    assert EXPERIENCE_COLD_DIRNAME not in cold_store.COLD_DIRNAMES.values()
    assert not cold_store.is_managed_relative(f"{EXPERIENCE_COLD_DIRNAME}/2026-12-02_0123abcd.json")


def test_the_phone_sync_protocol_does_not_carry_cards():
    from memory import long_term_sync

    assert EXPERIENCES_FILENAME not in long_term_sync.FILES.values()
    assert not long_term_sync.managed_path(EXPERIENCES_FILENAME)
    assert not long_term_sync.managed_path(f"{EXPERIENCE_COLD_DIRNAME}/2026-12-02_0123abcd.json")


def test_export_takes_the_cards_and_browser_snapshots_do_not():
    """A snapshot restore would bring back cards a forget removed; the browser does not edit cards either."""
    from memory.analytics import export, snapshots

    assert EXPERIENCES_FILENAME in export._KEEPSAKE_RAW_FILES
    assert EXPERIENCES_FILENAME not in snapshots._SNAPSHOT_FILES
    assert not snapshots._is_allowed_snapshot_relpath(EXPERIENCES_FILENAME)


@pytest.mark.parametrize("export_kind", ["full", "single_character"])
def test_a_real_cloud_save_export_carries_active_cards_only(tmp_path, monkeypatch, export_kind):
    from types import SimpleNamespace

    from memory import experiences
    from memory.experiences import ExperienceStore
    from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
    from utils.cloudsave_runtime import export_cloudsave_character_unit, export_local_cloudsave_snapshot

    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm)
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 1)
    monkeypatch.setattr(experiences, "assert_cloudsave_writable", lambda *a, **kw: None)
    store = ExperienceStore(SimpleNamespace(memory_dir=str(cm.memory_dir)))
    store.upsert_keyed("小满", "watch:old", kind="video", source="watch_together", title="ZQXCOLDCARD")
    store.upsert_keyed("小满", "watch:new", kind="video", source="watch_together", title="ZQXACTIVECARD")
    assert list(Path(store.cold_dir("小满")).glob("*.json")), "the first card was meant to go cold"

    if export_kind == "full":
        export_local_cloudsave_snapshot(cm)
    else:
        export_cloudsave_character_unit(cm, "小满")

    exported = [path for path in Path(cm.cloudsave_dir).rglob("*") if path.is_file()]
    texts = {path: path.read_text(encoding="utf-8", errors="replace") for path in exported if path.suffix == ".json"}
    assert any(path.name == EXPERIENCES_FILENAME and "ZQXACTIVECARD" in text for path, text in texts.items())
    assert not any(EXPERIENCE_COLD_DIRNAME in path.parts for path in exported)
    assert not any("ZQXCOLDCARD" in text for text in texts.values())


# How each language's cloud-save page opens the sentence listing what a snapshot leaves out.
COLD_CARDS_LEFT_OUT = {
    "docs/api/rest/cloudsave.md": "does not include",
    "docs/zh-CN/api/rest/cloudsave.md": "不包含",
    "docs/ja/api/rest/cloudsave.md": "含まれません",
}


def _says_cold_cards_stay_behind(text: str, phrase: str) -> bool:
    """Whether the paragraph naming the cold directory is the one that says what is NOT in a snapshot."""
    name = f"`{EXPERIENCE_COLD_DIRNAME}/`"
    return any(name in paragraph and phrase in paragraph for paragraph in text.split("\n\n"))


@pytest.mark.parametrize("doc", sorted(COLD_CARDS_LEFT_OUT))
def test_the_cloud_save_docs_say_cold_cards_stay_behind(doc):
    phrase = COLD_CARDS_LEFT_OUT[doc]
    assert _says_cold_cards_stay_behind((ROOT / doc).read_text(encoding="utf-8"), phrase), doc
    # Naming the directory is not enough: a page that said it IS uploaded names it too.
    assert not _says_cold_cards_stay_behind(f"The snapshot also uploads `{EXPERIENCE_COLD_DIRNAME}/`.", phrase)


# ── fact extraction prompts ────────────────────────────────────────────

FACT_TABLES = {
    "FACT_EXTRACTION_PROMPT": prompts.FACT_EXTRACTION_PROMPT,
    "FACT_EXTRACTION_BATCH_PROMPT": prompts.FACT_EXTRACTION_BATCH_PROMPT,
    "FACT_EXTRACTION_AI_AWARE_PROMPT": prompts.FACT_EXTRACTION_AI_AWARE_PROMPT,
}
# A phrase of the "three cases" rule in each language: status in one sentence, with event_when.
ONE_SENTENCE_RULE = {
    "zh": "只提取成一句话的近况", "zh-TW": "只擷取成一句話的近況", "en": "ONE sentence of recent status",
    "ja": "一文の近況としてだけ抽出", "ko": "한 문장의 근황으로만 추출", "ru": "ОДНОЙ фразой о текущем занятии",
    "es": "UNA sola frase de situación reciente", "pt": "UMA única frase de situação recente",
}
NOT_EXTRACTED_RULE = {
    "zh": "作品内部的细节不提取", "zh-TW": "作品內部的細節不擷取", "en": "Details from inside a work are not extracted",
    "ja": "作品の中の細部は抽出しない", "ko": "작품 안의 세부 내용은 추출하지 않음",
    "ru": "Подробности изнутри произведения не извлекаются",
    "es": "Los detalles del interior de una obra no se extraen",
    "pt": "Os detalhes do interior de uma obra não são extraídos",
}


@pytest.mark.parametrize("table", sorted(FACT_TABLES))
@pytest.mark.parametrize("lang", LANGS)
def test_every_fact_prompt_separates_people_from_works(table, lang):
    text = FACT_TABLES[table][lang]
    assert set(FACT_TABLES[table]) == set(LANGS)
    assert ONE_SENTENCE_RULE[lang] in text, "the one-sentence status rule is missing"
    assert NOT_EXTRACTED_RULE[lang] in text, "the rule against extracting a work's details is missing"
    assert text.count("event_when") >= 2
    assert "<WHO>" not in text


CORRECTION_NOT_EXTRACTED = {
    "zh": "纠正同样不提取", "zh-TW": "糾正同樣不擷取", "en": "A correction about any of these is not extracted either",
    "ja": "訂正も抽出しない", "ko": "정정도 추출하지 않음", "ru": "Исправления, касающиеся всего этого, тоже не извлекаются",
    "es": "Tampoco se extrae una corrección", "pt": "Uma correção sobre qualquer uma dessas coisas também não é extraída",
}


@pytest.mark.parametrize("table", sorted(FACT_TABLES))
@pytest.mark.parametrize("lang", LANGS)
def test_a_correction_about_a_work_is_not_a_fact_either(table, lang):
    """The next rule in the same prompt says every correction is extracted; the boundary comes first.

    "I got it wrong, the leader in the show is B" corrects a detail of the
    work, not something about the person.
    """
    lines = FACT_TABLES[table][lang].splitlines()
    [inside_a_work] = [line for line in lines if CORRECTION_NOT_EXTRACTED[lang] in line]
    assert inside_a_work.startswith("  - "), "it belongs to the case about what is inside a work"


@pytest.mark.parametrize("lang", LANGS)
def test_path_b_no_longer_asks_for_what_is_on_the_screen(lang):
    text = prompts.FACT_EXTRACTION_AI_AWARE_PROMPT[lang]
    for retired in ("屏幕/活动上下文", "螢幕/活動上下文", "grounded fact", "screen/activity context",
                    "画面/活動コンテキスト", "화면/활동 컨텍스트", "экранного/активного контекста",
                    "contexto de pantalla/actividad", "contexto de tela/atividade"):
        assert retired not in text
    assert "{MASTER_NAME}" in text and "{LANLAN_NAME}" in text


@pytest.mark.parametrize("lang", LANGS)
def test_the_prompts_explain_exactly_the_marks_the_code_renders(lang):
    screen = prompts.get_fact_source_context_tag("live_vision", lang)
    push = prompts.get_fact_source_context_tag("system_push", lang)
    assert screen and push and screen != push
    assert screen in prompts.FACT_EXTRACTION_PROMPT[lang]
    assert push not in prompts.FACT_EXTRACTION_PROMPT[lang], "the user-only pass never sees a reply"
    assert screen in prompts.FACT_EXTRACTION_AI_AWARE_PROMPT[lang] and push in prompts.FACT_EXTRACTION_AI_AWARE_PROMPT[lang]
    assert screen not in prompts.FACT_EXTRACTION_BATCH_PROMPT[lang]
    assert prompts.get_fact_source_context_tag("made_up", lang) == ""


# ── summary prompts ────────────────────────────────────────────────────

LEAD_INS = {
    "zh": ("眼下：", "之前："), "zh-TW": ("眼下：", "之前："), "en": ("Right now:", "Earlier:"),
    "ja": ("いま：", "これまで："), "ko": ("지금:", "앞서:"), "ru": ("Сейчас:", "До этого:"),
    "es": ("Ahora:", "Hace poco:"), "pt": ("Agora:", "Há pouco:"),
}
SUMMARY_TABLES = {
    "RECENT_HISTORY_MANAGER_PROMPT": prompts.RECENT_HISTORY_MANAGER_PROMPT,
    "DETAILED_RECENT_HISTORY_MANAGER_PROMPT": prompts.DETAILED_RECENT_HISTORY_MANAGER_PROMPT,
    "FURTHER_SUMMARIZE_PROMPT": prompts.FURTHER_SUMMARIZE_PROMPT,
}


@pytest.mark.parametrize("table", sorted(SUMMARY_TABLES))
@pytest.mark.parametrize("lang", LANGS)
def test_every_summary_prompt_keeps_one_structure(table, lang):
    text = SUMMARY_TABLES[table][lang]
    now, earlier = LEAD_INS[lang]
    assert now in text and earlier in text, "the paragraph lead-ins are missing"
    assert "`---`" in text, "the older-content divider rule is missing"
    # The conversation placeholder is filled by % formatting in one caller and replace in another.
    assert text.count("%s") == 1 and text.replace("%s", "").count("%") == 0
    assert '"summary"' in text
    assert re.search(r"======以下为(对话|内容)======\n%s\n======以上为(对话|内容)======", text), "watermark changed"


def _memo_label(lang: str) -> str:
    """What the memo at the head of the history is called in that language (its stored prefix)."""
    from config.prompts.prompts_sys import MEMORY_MEMO_WITH_SUMMARY

    return MEMORY_MEMO_WITH_SUMMARY[lang].split("{summary}", 1)[0].strip().rstrip(":：").strip()


@pytest.mark.parametrize("table", ["RECENT_HISTORY_MANAGER_PROMPT", "DETAILED_RECENT_HISTORY_MANAGER_PROMPT"])
@pytest.mark.parametrize("lang", LANGS)
def test_the_divider_rule_is_about_the_memo_only(table, lang):
    """A user may put a line of dashes in a message; what follows it is not older content."""
    [rule] = [line for line in SUMMARY_TABLES[table][lang].splitlines() if line.count("`---`") >= 3]
    assert _memo_label(lang) in rule, "the rule must say whose divider it means"
    assert rule.count("`---`") == 4, "and that a divider anywhere else is ordinary text"


# How long the first pass is told the whole summary may be: unit, counted in characters?, then the
# number for the everyday prompt and for the detailed one (/renew, /settle).
LENGTH_UNIT = {
    "zh": ("字", True), "zh-TW": ("字", True), "ja": ("字", True), "ko": ("자", True),
    "en": ("words", False), "ru": ("слов", False), "es": ("palabras", False), "pt": ("palavras", False),
}
LENGTH_NUMBER = {
    "RECENT_HISTORY_MANAGER_PROMPT": {
        "zh": 500, "zh-TW": 500, "ja": 500, "ko": 500, "en": 300, "ru": 220, "es": 280, "pt": 280,
    },
    "DETAILED_RECENT_HISTORY_MANAGER_PROMPT": {
        "zh": 800, "zh-TW": 800, "ja": 800, "ko": 800, "en": 500, "ru": 350, "es": 450, "pt": 450,
    },
}


# The words that take verbatim content out of the length, not merely "keep it when trimming".
VERBATIM_KEPT = {
    "zh": "不计入这个长度", "zh-TW": "不計入這個長度", "en": "does not count towards this length",
    "ja": "この長さに数えず", "ko": "이 길이에 넣지 않고", "ru": "в этот объём не входит",
    "es": "no cuenta para esta extensión", "pt": "não conta para esta extensão",
}


@pytest.mark.parametrize("table", ["RECENT_HISTORY_MANAGER_PROMPT", "DETAILED_RECENT_HISTORY_MANAGER_PROMPT"])
@pytest.mark.parametrize("lang", LANGS)
def test_the_first_pass_is_told_how_long_the_summary_may_be(table, lang):
    """The memo is fed back whole, so the model can carry all of it forward.

    Without a length it grows round after round until it passes
    RECENT_SUMMARY_MAX_TOKENS and every compression pays for a second model
    call. The stated length, in tokens of that language's own prose, has to
    stay clear of that size.
    """
    from config import RECENT_SUMMARY_MAX_TOKENS
    from utils.tokenize import count_tokens

    unit, by_characters = LENGTH_UNIT[lang]
    number = LENGTH_NUMBER[table][lang]
    prompt = SUMMARY_TABLES[table][lang]
    [rule] = [line for line in prompt.splitlines() if re.search(rf"{number}\s*{unit}", line)]
    # The everyday summary is the one a conversation waits for: it is told to be shorter.
    assert LENGTH_NUMBER["RECENT_HISTORY_MANAGER_PROMPT"][lang] < LENGTH_NUMBER["DETAILED_RECENT_HISTORY_MANAGER_PROMPT"][lang]
    now, earlier = LEAD_INS[lang]
    assert earlier.rstrip("：:") in rule, "what to drop first when it does not fit"
    assert now.rstrip("：:") in rule, "and what to keep"
    # A request the prompt says to record word for word may itself be long:
    # the length gives way to it, not the other way round.
    assert VERBATIM_KEPT[lang] in rule

    prose = re.sub(r"[`\"{}%=\-\[\]]", " ", prompt)
    units = len(re.sub(r"\s", "", prose)) if by_characters else len(prose.split())
    tokens_per_unit = count_tokens(prose) / units
    assert number * tokens_per_unit <= RECENT_SUMMARY_MAX_TOKENS * 0.85


@pytest.mark.parametrize("lang", LANGS)
def test_the_first_pass_says_newer_messages_are_not_shown(lang):
    hint = {
        "zh": "没有给你看", "zh-TW": "沒有給你看", "en": "not shown to you", "ja": "あなたに見せていない",
        "ko": "보여 주지 않은", "ru": "вам не показаны", "es": "no se te muestran", "pt": "não são mostradas a você",
    }[lang]
    assert hint in prompts.RECENT_HISTORY_MANAGER_PROMPT[lang]
    assert hint in prompts.DETAILED_RECENT_HISTORY_MANAGER_PROMPT[lang]
    assert hint not in prompts.FURTHER_SUMMARIZE_PROMPT[lang], "the second pass sees a whole summary"


@pytest.mark.parametrize("lang", LANGS)
def test_the_stale_hint_and_the_structure_agree_on_one_divider(lang):
    assert "---" in prompts.SUMMARY_STALE_HINT[lang]
    now, _earlier = LEAD_INS[lang]
    assert now not in prompts.SUMMARY_STALE_HINT[lang]


@pytest.mark.parametrize("lang", LANGS)
def test_the_experience_addendum_is_complete_in_every_language(lang):
    template = prompts.SUMMARY_EXPERIENCE_ADDENDUM[lang]
    assert set(prompts.SUMMARY_EXPERIENCE_ADDENDUM) == set(LANGS) == set(prompts.SUMMARY_EXPERIENCE_CATALOG_EMPTY)
    for token in ('"experiences"', '"action"', '"update"', '"create"', '"id"', '"kind"', '"title"', '"status"',
                  '"progress"', '"summary"', '"outcome"', '"user_reaction"', '"ongoing"', '"completed"',
                  '"video"', '"game"', '"media"', '"activity"', "{CATALOG}", "{MASTER_NAME}", "{LANLAN_NAME}"):
        assert token in template, token
    assert str(EXPERIENCE_OPS_PER_COMPRESS_MAX) in template, "the cap the parser applies must be stated"
    assert _memo_label(lang) in template, "it must say the memo is background, not a source of cards"
    assert LEAD_INS[lang][1].rstrip("：:") in template, "it must name the paragraph a finished thing is shortened in"
    assert template.count("======") == 4

    rendered = prompts.render_summary_experience_addendum(
        lang, ["[exp_1] video/ongoing | {MASTER_NAME} %s"], master_name="Alice", character_name="Neko",
    )
    assert "{CATALOG}" not in rendered and "{LANLAN_NAME}" not in rendered and "Alice" in rendered and "Neko" in rendered
    # A title is data: a placeholder or a format token inside it is left exactly as written.
    assert "[exp_1] video/ongoing | {MASTER_NAME} %s" in rendered
    empty = prompts.render_summary_experience_addendum(lang, [], master_name="Alice", character_name="Neko")
    assert prompts.SUMMARY_EXPERIENCE_CATALOG_EMPTY[lang] in empty


def test_new_prompt_text_never_uses_a_subordinate_form_of_address():
    blocks = [text for table in (prompts.SUMMARY_EXPERIENCE_ADDENDUM, prompts.EXPERIENCE_WATCH_SUMMARY,
                                 prompts.EXPERIENCE_VISIT_TITLE, prompts.EXPERIENCE_THEATER_ENDING,
                                 prompts.EXPERIENCE_GAME_TITLE, *prompts.FACT_SOURCE_CONTEXT_TAG.values())
              for text in table.values()]
    # The rules added to the existing tables, found by the line they start with.
    for table in (*SUMMARY_TABLES.values(), *FACT_TABLES.values()):
        for lang, text in table.items():
            blocks.extend(
                line for line in text.splitlines()
                if ONE_SENTENCE_RULE[lang] in line or NOT_EXTRACTED_RULE[lang] in line
                or LEAD_INS[lang][0] in line or LEAD_INS[lang][1] in line
            )
    assert len(blocks) > 100
    for text in blocks:
        # The placeholder is the user's own name at run time, not a form of address.
        assert find_visit_forbidden_terms(text.replace("{MASTER_NAME}", "")) == [], text[:80]


@pytest.mark.parametrize("name", [
    "EXPERIENCE_WATCH_SUMMARY", "EXPERIENCE_WATCH_PROGRESS", "EXPERIENCE_WATCH_PROGRESS_NO_DURATION",
    "EXPERIENCE_WATCH_COMPLETED", "EXPERIENCE_THEATER_ENDING", "EXPERIENCE_THEATER_UNTITLED",
    "EXPERIENCE_VISIT_TITLE", "EXPERIENCE_GAME_TITLE", "EXPERIENCE_GAME_SCORE",
])
def test_channel_wording_exists_in_every_language_with_the_same_slots(name):
    table = getattr(prompts, name)
    assert set(table) == set(LANGS)
    slots = {lang: sorted(re.findall(r"\{(\w+)\}", text)) for lang, text in table.items()}
    assert len({tuple(found) for found in slots.values()}) == 1, slots
