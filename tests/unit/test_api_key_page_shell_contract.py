"""Static contract for the AI service page (/api_key) shell.

The page is laid out as one screen per step: a home screen (state pill, three
plan cards, the guide in the corner) and three screens behind it that hold the
existing form. Nothing here renders the page; the checks read the template, the
stylesheet, the home script and the locale files, so they run in the unit job.

What the page promises and these tests pin:

* every block of the form says which screen it belongs to, and nothing is left
  without a screen;
* the hooks api_key_settings.js relies on survive the new layout (inline
  ``display: none`` on the two collapsible bodies, the save bar and the status
  line outside ``#main-content``);
* the home script only reads the form: it never fetches, never assigns a form
  value, and its copy exists in all eight languages;
* the stylesheet uses the design tokens only, and the page background can be
  switched in one place.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "templates" / "api_key_settings.html"
STYLESHEET = ROOT / "static" / "css" / "api_key_settings.css"
HOME_SCRIPT = ROOT / "static" / "js" / "api_key_home.js"
LOCALES = ("en", "ja", "ko", "zh-CN", "zh-TW", "ru", "es", "pt")
VIEWS = {"home", "key", "plans", "advanced"}
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


def _template() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


class _Tree(HTMLParser):
    """Record every element with its attributes and its chain of ancestors."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[dict] = []
        self.nodes: list[dict] = []

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": dict(attrs), "parents": [n["attrs"].get("id") for n in self.stack], "parent": self.stack[-1] if self.stack else None}
        self.nodes.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if tag in VOID_TAGS:
            return
        assert self.stack and self.stack[-1]["tag"] == tag, f"unbalanced </{tag}> near line {self.getpos()[0]}"
        self.stack.pop()


def _tree() -> _Tree:
    source = re.sub(r"\{%.*?%\}", "", _template(), flags=re.S)
    tree = _Tree()
    tree.feed(source)
    assert tree.stack == [], "the template leaves elements open"
    return tree


def _by_id(tree: _Tree, element_id: str) -> dict:
    matches = [node for node in tree.nodes if node["attrs"].get("id") == element_id]
    assert len(matches) == 1, f"expected exactly one #{element_id}, found {len(matches)}"
    return matches[0]


def test_page_loads_the_style_library_before_its_own_sheet_and_scripts():
    template = _template()
    order = [
        "/static/css/neko-ui.css",
        "/static/css/window_controls.css",
        "/static/css/neko-page.css",
        "/static/css/api_key_settings.css",
    ]
    positions = [template.index(name) for name in order]
    assert positions == sorted(positions)
    assert "dark-mode.css" not in template
    # The home script builds its parts with the NekoUI factories, so both
    # library scripts come first; all three are deferred and run in this order.
    scripts = re.findall(r'<script src="(/static/[^"?]+)[^"]*"( defer)?></script>', template)
    deferred = [src for src, defer in scripts if defer]
    for name in ("/static/avatar/avatar-ui-icons.js", "/static/neko-ui.js", "/static/js/api_key_home.js"):
        assert name in deferred, f"{name} must be loaded with defer"
    assert deferred.index("/static/avatar/avatar-ui-icons.js") < deferred.index("/static/neko-ui.js") < deferred.index("/static/js/api_key_home.js")


def test_body_is_a_standalone_stellar_page_with_a_switchable_background():
    body = next(node for node in _tree().nodes if node["tag"] == "body")
    classes = body["attrs"]["class"].split()
    assert {"nk", "nk-standalone-page", "api-key-settings-page"} <= set(classes)
    # One word in the template picks the page background; both are styled.
    assert body["attrs"]["data-ai-bg"] in {"window", "header"}
    css = STYLESHEET.read_text(encoding="utf-8")
    assert 'body.api-key-settings-page[data-ai-bg="window"]' in css
    # "header" is the stock standalone page: it must not need any rule of its own.
    assert '[data-ai-bg="header"]' not in css


def test_every_block_of_the_form_belongs_to_a_screen():
    tree = _tree()
    main = _by_id(tree, "ai-main")
    assert main["attrs"]["data-view"] == "home"
    assert "container-content" in main["parent"]["attrs"]["class"].split(), "the scroll container keeps the class the settings script looks for"
    children = [node for node in tree.nodes if node["parent"] is main]
    seen: set[str] = set()
    for child in children:
        if child["attrs"].get("id") == "current-api-key":
            continue  # a state holder the script writes into; never shown
        views = set((child["attrs"].get("data-ai-view") or "").split())
        label = child["attrs"].get("id") or child["attrs"].get("class")
        assert views, f"block {label!r} has no data-ai-view: it would show on no screen"
        assert views <= VIEWS, f"block {label!r} names an unknown screen: {views - VIEWS}"
        seen |= views
    assert seen == VIEWS
    css = STYLESHEET.read_text(encoding="utf-8")
    for view in sorted(VIEWS):
        assert f'.ai-main[data-view="{view}"] > :not([data-ai-view~="{view}"])' in css

    def screen_of(element_id: str) -> str:
        node = _by_id(tree, element_id)
        while node["parent"] is not main:
            node = node["parent"]
        return node["attrs"]["data-ai-view"]

    assert screen_of("coreApiSelect") == "key"
    assert screen_of("apiKeyInput") == "key"
    assert screen_of("assistApiSelect") == "key"
    assert screen_of("assistApiKeyInput") == "key"
    assert screen_of("subscription-cards") == "plans"
    assert screen_of("key-book-inputs") == "advanced"
    assert screen_of("custom-api-container") == "advanced"
    assert screen_of("disableTts") == "advanced"
    assert screen_of("plugin-api-settings-link") == "advanced"


def test_hooks_the_settings_script_relies_on_survive_the_layout():
    tree = _tree()
    # toggleKeyBook() and toggleCustomApiSection() compare the inline style.
    for element_id in ("key-book-options", "custom-api-options", "custom-api-container"):
        assert _by_id(tree, element_id)["attrs"].get("style") == "display: none;"
    # While saving, #main-content is inert; the save button, the status line and
    # the guide stay outside it.
    for element_id in ("save-settings-btn", "status", "ai-guide"):
        assert "main-content" not in _by_id(tree, element_id)["parents"], element_id
    assert _by_id(tree, "save-settings-btn")["attrs"]["onclick"] == "save_button_down(event)"
    # The status line gets its whole class rewritten by the script; it is styled by id.
    assert _by_id(tree, "status")["attrs"]["class"] == "status"
    # Model cards: the header is the element right before its content, and holds .toggle-icon.
    contents = [node for node in tree.nodes if "model-content" in (node["attrs"].get("class") or "").split()]
    assert len(contents) == 15
    for content in contents:
        siblings = [node for node in tree.nodes if node["parent"] is content["parent"]]
        header = siblings[siblings.index(content) - 1]
        assert "model-header" in header["attrs"]["class"].split(), content["attrs"]["id"]
        assert any(node["parent"] is header and node["attrs"].get("class") == "toggle-icon" for node in tree.nodes), content["attrs"]["id"]


def test_on_off_controls_use_the_library_switch():
    tree = _tree()
    for element_id in ("disableTts", "useMimoTokenPlan", "enableCustomApi"):
        node = _by_id(tree, element_id)
        assert node["attrs"]["type"] == "checkbox"
        assert "nk-switch" in node["attrs"].get("class", "").split(), element_id


def test_template_carries_no_inline_colours_or_sizes():
    styles = set(re.findall(r'style="([^"]*)"', _template()))
    assert styles <= {"display: none;", "display: none !important;"}, sorted(styles)


def test_page_tutorial_is_not_started_on_this_page():
    template = _template()
    # The shared tutorial scripts stay loaded (other pages and tests rely on them)...
    assert "/static/tutorial/core/page-tutorial-manager.js" in template
    assert "initUniversalTutorialManager();" in template
    # ...but this page never starts its own page tutorial.
    assert not re.search(r"^\s*initPageTutorialManager\(\);", template, re.M)


def test_stylesheet_uses_design_tokens_only():
    css = re.sub(r"/\*.*?\*/", "", STYLESHEET.read_text(encoding="utf-8"), flags=re.S)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "hard-coded hex colour"
    assert not re.search(r"\b(?:rgb|rgba|hsl|hsla)\(", css), "hard-coded colour function"
    assert "@import" not in css
    assert "[data-theme" not in css, "themes are switched by the tokens, not by per-theme rules"
    assert "::-webkit-scrollbar" not in css and "scrollbar-color" not in css and "scrollbar-gutter" not in css
    # Only the seven registered type sizes, and nothing heavier than 500.
    assert not re.search(r"font-size:\s*[\d.]+(?:px|rem|em)", css)
    weights = {int(value) for value in re.findall(r"font(?:-weight)?:\s*(\d{3})\b", css)}
    assert weights <= {400, 500}, weights
    # A hidden state holder: the script overwrites its inline display.
    assert re.search(r"#current-api-key\s*\{\s*display:\s*none\s*!important;", css)
    # chatgpt_settings.test.cjs forbids a bottom margin on this card.
    assert not re.search(r"#chatgpt-settings\s*\{[^}]*margin-bottom:", css)


def test_guide_entries_sit_right_under_the_field_they_explain():
    """How to get a key / how to find the Host: one entry each, in the row of the field it is about.

    While the field is empty the entry is a full-width note; once filled it shrinks to its
    button. The stylesheet tells the two apart by :placeholder-shown, with no script involved.
    """
    tree = _tree()

    def classes(node: dict) -> list[str]:
        return (node["attrs"].get("class") or "").split()

    # The quick-start dialog opens from the key row, not from a corner of the card heading.
    button = _by_id(tree, "api-quick-start-button")
    assert button["attrs"]["aria-controls"] == "api-quick-start-dialog"
    assert button["attrs"]["data-i18n"] == "api.ai.how.key"
    strip = button["parent"]
    assert {"ai-howto", "nk-note"} <= set(classes(strip))
    assert strip["parent"] is _by_id(tree, "apiKeyInput")["parent"]
    row_children = [node for node in tree.nodes if node["parent"] is strip["parent"]]
    assert row_children.index(strip) == row_children.index(_by_id(tree, "apiKeyInput")) + 1

    # The Host entry is the handle of the fold that holds the steps.
    summaries = [node for node in tree.nodes if node["tag"] == "summary" and "bailianWorkspaceRow" in node["parents"]]
    assert len(summaries) == 1
    summary = summaries[0]
    assert {"ai-howto", "nk-note"} <= set(classes(summary))
    assert "ai-howto-fold" in classes(summary["parent"]) and summary["parent"]["tag"] == "details"
    inside = [node["attrs"].get("data-i18n") for node in tree.nodes if node["parent"] is summary]
    assert inside == [None, "api.ai.how.hostLead", "api.ai.how.host"]
    assert _by_id(tree, "bailianWorkspaceConsoleLink")["parent"]["parent"]["parent"]["parent"] is summary["parent"]

    css = STYLESHEET.read_text(encoding="utf-8")
    loud = (
        ":is(.field-row:has(#apiKeyInput:placeholder-shown:not(:disabled)), "
        "#bailianWorkspaceRow:has(#bailianWorkspaceIdInput:placeholder-shown))"
    )
    assert f"{loud} .ai-howto__lead {{ display: block; }}" in css
    assert ".ai-howto__icon, .ai-howto__lead { display: none; }" in css

    # The Host row starts below the fold of the default window: the scroll area says so.
    script = HOME_SCRIPT.read_text(encoding="utf-8")
    assert "UI.attachScrollHint(stage)" in script
    assert ".ai-stage > .nk-scrollhint > .nk-scrollhint__fade" in css


def test_home_script_only_reads_the_form():
    script = HOME_SCRIPT.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", script, flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
    assert "fetch(" not in code and "XMLHttpRequest" not in code and "sendBeacon" not in code
    assert not re.search(r"\.value\s*=[^=]", code), "the home script must not write into a form control"
    assert not re.search(r"\.checked\s*=[^=]", code)
    assert "localStorage" not in code and "sessionStorage" not in code
    # It degrades to the plain long page when the style library is missing.
    assert "main.removeAttribute('data-view')" in code
    # Key-book deep links (?focus=key_book, the shortcut links) live on the advanced screen.
    assert "window.expandAndScrollToKeyBook = function" in code
    assert "show(screenOfKeyBookTarget(options), { instant: true })" in code
    # The compact form of the guide and the stylesheet's last tier use the same query.
    query = re.search(r"COMPACT_QUERY = '([^']+)'", code).group(1)
    assert f"@media {query}" in STYLESHEET.read_text(encoding="utf-8")


def _home_copy() -> dict[str, str]:
    """Every api.ai.* key and its Chinese fallback: the script's table plus the template's own."""
    script = HOME_SCRIPT.read_text(encoding="utf-8")
    pairs = dict(re.findall(r"\['(api\.ai\.[A-Za-z.]+)', '([^']*)'\]", script))
    assert len(pairs) >= 35
    in_template = dict(re.findall(r'data-i18n="(api\.ai\.[A-Za-z.]+)">([^<]*)<', _template()))
    # The two guide entries (how to get a key, how to find the Host) are plain markup in the form.
    assert {"api.ai.how.keyLead", "api.ai.how.key", "api.ai.how.hostLead", "api.ai.how.host"} <= set(in_template)
    assert not set(pairs) & set(in_template)
    pairs.update(in_template)
    return pairs


def _lookup(messages: dict, dotted: str):
    node = messages
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


@pytest.mark.parametrize("locale", LOCALES)
def test_home_copy_exists_in_every_language(locale):
    messages = json.loads((ROOT / "static" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    copy = _home_copy()
    for key in copy:
        value = _lookup(messages, key)
        assert isinstance(value, str) and value.strip(), f"{locale} lacks {key}"
        # One line, one sentence, no full stop; and never the owner/servant wording.
        assert "\n" not in value and not value.rstrip().endswith((".", "。")), f"{locale} {key}: {value!r}"
        assert not re.search("master|主人|ご主人|주인|хозяин", value, re.I), f"{locale} {key}"
    # No key under api.ai is left without a user in the script.
    def leaves(node, prefix):
        for name, value in node.items():
            path = f"{prefix}.{name}"
            if isinstance(value, dict):
                yield from leaves(value, path)
            else:
                yield path

    assert set(leaves(messages["api"]["ai"], "api.ai")) == set(copy)
    if locale == "zh-CN":
        # The Chinese text in the script is the fallback for a missing bundle; keep the two in step.
        for key, fallback in copy.items():
            assert _lookup(messages, key) == fallback, key


@pytest.mark.parametrize("locale", LOCALES)
def test_page_and_menu_entry_share_one_name(locale):
    messages = json.loads((ROOT / "static" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    name = messages["avatarMenu"]["quick"]["tiles"]["aiService"]
    assert messages["api"]["settings"] == name
    assert messages["settings"]["menu"]["apiKeys"] == name
