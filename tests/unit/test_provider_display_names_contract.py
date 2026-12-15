"""Provider names shown to the user are brand names and nothing else.

Notes such as "watermarked by default" or "not available in China" used to sit in
brackets inside the name, so a closed dropdown cut them off half way. They belong to
the help bubble of the card. These checks keep the names short, keep two entries of
one dropdown apart without a bracket, and keep machine-translated brands out.
"""

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LOCALES = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
NAME_GROUPS = (
    ("api", "coreProviderNames"),
    ("api", "assistProviderNames"),
    ("api", "keyBook"),
    ("api", "providerNames"),
    ("voice", "provider"),
)
# Written in Latin letters by the brands themselves, so the same in every language.
UNTRANSLATED = {
    "openai": "OpenAI",
    "gemini": "Gemini",
    "deepseek": "DeepSeek",
    "claude": "Claude",
    "grok": "Grok",
    "kimi": "Kimi",
    "kimi_code": "Kimi Code",
    "minimax": "MiniMax",
    "mimo": "MiMo",
    "elevenlabs": "ElevenLabs",
    "vllm_omni": "vLLM-Omni",
}


def _names(locale: str, group: tuple[str, str]) -> dict[str, str]:
    data = json.loads((REPO / "static" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    return data[group[0]][group[1]]


def _with_bracket(names: dict[str, str]) -> dict[str, str]:
    return {key: name for key, name in names.items() if any(mark in name for mark in "()（）")}


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("group", NAME_GROUPS, ids=".".join)
def test_provider_names_carry_no_bracketed_note(locale: str, group: tuple[str, str]) -> None:
    assert _with_bracket(_names(locale, group)) == {}


@pytest.mark.parametrize("locale", LOCALES)
def test_the_free_entry_reads_the_same_in_both_dropdowns(locale: str) -> None:
    """The settings script relabels the general-model entry with api.freeVersion."""
    api = json.loads((REPO / "static" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))["api"]
    assert api["freeVersion"] == api["assistProviderNames"]["free"] == api["coreProviderNames"]["free"]


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("group", NAME_GROUPS, ids=".".join)
def test_brands_are_not_translated(locale: str, group: tuple[str, str]) -> None:
    names = _names(locale, group)
    wrong = {key: names[key] for key, brand in UNTRANSLATED.items() if key in names and names[key] != brand}
    assert wrong == {}


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("group", NAME_GROUPS[:3] + NAME_GROUPS[4:], ids=".".join)
def test_two_entries_of_one_list_never_share_a_name(locale: str, group: tuple[str, str]) -> None:
    names = list(_names(locale, group).values())
    assert sorted(name for name in set(names) if names.count(name) > 1) == []


def test_fallback_names_in_the_config_follow_the_same_rule() -> None:
    """Providers without a locale key show the name from the config file as it is."""
    config = json.loads((REPO / "config" / "api_providers.json").read_text(encoding="utf-8"))
    for group in ("core_api_providers", "assist_api_providers"):
        names = {key: profile["name"] for key, profile in config[group].items()}
        assert names, group
        assert _with_bracket(names) == {}
        zh = _names("zh-CN", ("api", "coreProviderNames" if group.startswith("core") else "assistProviderNames"))
        assert {key: name for key, name in names.items() if key in zh and zh[key] != name} == {}
