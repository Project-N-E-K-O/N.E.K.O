"""Contracts for grouped shell initialization in static template tests."""

import json
from pathlib import Path
import re
import shutil

import pytest

from tests.node_harness import run_node_script
from tests.support.shell_template import expand_init_domains


def test_expand_init_domains_keeps_order_duplicates_versions_and_other_attributes():
    prefix = '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" '
    html = prefix + 'data-init-domain="one, two,one" defer></script>'
    assert expand_init_domains(html).splitlines() == [
        prefix + f'data-init-domain="{domain}" defer></script>'
        for domain in ("one", "two", "one")
    ]


def test_expand_init_domains_ignores_comments_inline_code_and_unrelated_tags():
    native = '<script src="/static/other.js" data-init-domain="one,two"></script>'
    inline = "<script>const label = 'one,two';</script>"
    init = "<script data-init-domain='a,b' src='/static/dist/app-shell/init.js'></script>"
    assert expand_init_domains(f"<!--{init}-->{native}{inline}{init}") == (
        native + inline + init.replace("a,b", "a") + "\n" + init.replace("a,b", "b")
    )


ROOT = Path(__file__).resolve().parents[2]
ENTRY = '<script src="/static/dist/app-shell/init.js?v={{ version }}" data-init-domain="pet-all"></script>'
FIRST = '<script data-shell-dependency src="/first.js?v=1"></script>'
LAST = '<script src="/last.js#v" data-shell-dependency></script>'
PLANS = {"pet-all": [
    {"after": None, "domains": ["early"]},
    {"after": "/first.js", "domains": ["middle", "more"]},
    {"after": "/last.js", "domains": ["last"]},
]}
BROKEN = [
    ENTRY + FIRST,  # Missing final dependency
    FIRST + ENTRY + LAST,
    ENTRY + LAST + FIRST,
    ENTRY + FIRST + FIRST + LAST,
    ENTRY + FIRST + LAST + ENTRY,
    ENTRY.replace("<script ", "<script async ") + FIRST + LAST,
    ENTRY.replace("pet-all", "pet-all,extra") + FIRST + LAST,
    ENTRY.replace("pet-all", "chat-all") + FIRST + LAST,
    ENTRY + "<!--" + FIRST + "-->" + LAST,
    ENTRY + FIRST.replace("data-shell-dependency", "") + LAST,
    ENTRY + FIRST.replace("data-shell-dependency", 'data-note="data-shell-dependency"') + LAST,
    ENTRY + FIRST.replace("/first.js", "https://other.invalid/first.js") + LAST,
    *[ENTRY + FIRST.replace("<script ", f"<script {attr} ") + LAST
      for attr in ("async", "defer", "nomodule", 'type="module"', 'type="application/json"')],
]


def test_only_marked_classic_script_can_advance_a_host():
    other = '<script src="/first.js"></script>'
    inline = """<script>let fake = '<script data-shell-dependency src="/first.js">';</script>"""
    prefix = ENTRY + inline + other
    assert expand_init_domains(prefix + FIRST + LAST, PLANS) == (
        prefix.replace("pet-all", "early") + FIRST + "\n" + ENTRY.replace("pet-all", "middle")
        + "\n" + ENTRY.replace("pet-all", "more") + LAST + "\n" + ENTRY.replace("pet-all", "last")
    )


@pytest.mark.parametrize("html", BROKEN)
def test_host_projection_rejects_broken_boundaries(html):
    with pytest.raises(ValueError):
        expand_init_domains(html, PLANS)


@pytest.mark.parametrize("page,host", [("index", "pet-all"), ("chat", "chat-all")])
def test_projections_follow_each_real_template_and_reject_a_missing_dependency(page, host):
    source = (ROOT / "templates" / f"{page}.html").read_text(encoding="utf-8")
    assert re.findall(r'data-init-domain="([^"]+)"', source) == [host]
    plan = json.loads((ROOT / "frontend/app-shell/domain-sources.json").read_text(encoding="utf-8"))["hostPlans"][host]
    html = expand_init_domains(source)
    previous = -1
    for stage in plan:
        if stage["after"]:
            anchor = html.index(stage["after"], previous + 1)
            assert previous < anchor
            previous = anchor
        for name in stage["domains"]:
            marker = f'data-init-domain="{name}"'
            assert html.count(marker) == 1
            assert previous < html.index(marker)
            previous = html.index(marker)
    with pytest.raises(ValueError):
        expand_init_domains(source.replace("data-shell-dependency", "", 1))


def test_node_projection_agrees_on_both_hosts_legacy_tags_and_invalid_order():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to compare the two static template readers")
    pages = [(ROOT / "templates" / name).read_text(encoding="utf-8") for name in ("index.html", "chat.html")]
    grouped = ENTRY.replace("pet-all", "one, two,one")
    inline = "<script>const note = 'no expansion';</script>"
    synthetic = [ENTRY + FIRST + LAST, f"<!--{ENTRY}-->{inline}{grouped}", *BROKEN]
    script = """
        const { expandInitDomains } = require(process.cwd() + '/tests/support/shell-template.cjs');
        const fs = require('node:fs');
        const input = JSON.parse(fs.readFileSync(0, 'utf8'));
        const actual = input.pages.map(html => expandInitDomains(html));
        for (const html of input.cases) {
            try { actual.push(expandInitDomains(html, input.plans)); }
            catch (error) {
                if (error.name !== 'Error') throw error;
                actual.push(null);
            }
        }
        console.log(JSON.stringify(actual));
    """
    result = run_node_script(
        node, script, cwd=ROOT, check=True, capture_output=True,
        input=json.dumps({"pages": pages, "cases": synthetic, "plans": PLANS}),
    )
    assert json.loads(result.stdout) == [
        *(expand_init_domains(page) for page in pages),
        *(expand_init_domains(item, PLANS) for item in synthetic[:2]),
        *([None] * len(BROKEN)),
    ]
