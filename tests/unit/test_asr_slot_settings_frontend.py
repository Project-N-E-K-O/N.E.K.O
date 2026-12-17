"""Run the ASR slot settings harness, and keep its URL check in step with the server's."""

import ast
import json
import os
import re
import shutil
from pathlib import Path

import pytest

from main_logic.asr_client.slot import normalize_custom_asr_url
from tests.node_harness import run_node_stdin

ROOT = Path(__file__).resolve().parents[2]

# The page refuses to save what the server would refuse, so both must agree on
# which URLs are usable. URL() lower-cases the host and drops a default port,
# so exact output is compared only where the input is already in that form.
URLS = [
    "http://lan-box:8081", "http://lan-box:8081/", "http://lan-box:8081/v1", "http://lan-box:8081/v1/",
    "https://asr.example/api/v2", " https://asr.example/v1/audio/transcriptions ",
    "http://localhost:8081", "http://[::1]:8081", "https://asr.example/v1?tenant=a",
    "http://192.168.1.5:8081/v1#frag", "http://user:pw@lan-box:8081/v1",
    "", "lan-box:8081", "ftp://lan-box/v1", "ws://lan-box:8081/v1", "http://:8081", "http://user@:8081",
    "http:///v1", "http://lan-box:0", "http://lan-box:99999", "http://lan-box:abc", "http://[::1",
    "http://lan box:8081", "http://lan-box:8081/v 1",
    # Out-of-range IPv4: URL() and httpx both refuse it.
    "http://256.1.1.1:8081",
    # Whitespace to Python only (U+0085) or to JS only (U+FEFF).
    "\x85http://lan-box:8081/v1\x85", "http://lan-box:8081/v\x851",
    "\ufeffhttp://lan-box:8081/v1",
    "http://lan-box:8081/v1\x00", "http://lan-box:8081/v\x7f1", "\x00http://lan-box:8081",
]
SPELLED_DIFFERENTLY = [
    "HTTP://LAN-BOX:8081/v1", "https://asr.example:443/v1", "http://lan-box:/v1",
    # URL() percent-encodes a non-ASCII path; the server keeps it as typed.
    "http://lan-box:8081/v\ufeff1",
]

_NORMALIZE_SCRIPT = """
const fs = require('node:fs');
const vm = require('node:vm');
const context = vm.createContext({ URL, window: {}, document: {} });
vm.runInContext(fs.readFileSync('static/js/asr_slot_settings.js', 'utf8'), context);
const urls = __URLS__;
process.stdout.write(JSON.stringify(urls.map(url => context.normalizeCustomAsrUrl(url))));
"""


def _node() -> str:
    node = shutil.which("node")
    if not node and not os.environ.get("CI"):
        pytest.skip("Node.js is not installed locally")
    assert node, "Node.js is required for the frontend behavior tests"
    return node


def test_asr_slot_settings_frontend():
    result = run_node_stdin(
        _node(), "require('./tests/frontend/asr_slot_settings.test.cjs');",
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_page_and_server_agree_on_custom_asr_urls():
    urls = URLS + SPELLED_DIFFERENTLY
    script = _NORMALIZE_SCRIPT.replace("__URLS__", json.dumps(urls))
    result = run_node_stdin(_node(), script, cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    page = dict(zip(urls, json.loads(result.stdout)))
    for url in urls:
        server = normalize_custom_asr_url(url)
        assert bool(page[url]) == bool(server), (url, page[url], server)
        if url in URLS:
            assert page[url] == server, url


_WHITESPACE_SCRIPT = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const context = vm.createContext({ URL, window: {}, document: {} });
vm.runInContext(fs.readFileSync('static/js/asr_slot_settings.js', 'utf8'), context);
const jsWhitespace = [];
for (let code = 0; code <= 0x10ffff; code += 1) {
    if (code >= 0xd800 && code <= 0xdfff) continue;
    if (/\s/.test(String.fromCodePoint(code))) jsWhitespace.push(code);
}
const urls = __URLS__;
process.stdout.write(JSON.stringify({
    jsWhitespace,
    page: urls.map(url => [context.trimLikeServer(url), context.normalizeCustomAsrUrl(url)]),
}));
"""


def _page_whitespace(urls: list[str]) -> dict:
    script = _WHITESPACE_SCRIPT.replace("__URLS__", json.dumps(urls))
    result = run_node_stdin(_node(), script, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_page_and_server_agree_on_every_whitespace_character():
    # Python's isspace() and JS \s disagree on some characters (U+0085 and
    # U+FEFF today). Whatever either side calls whitespace, the page must trim
    # it as the server's strip() does -- that trimmed URL is what it sends --
    # and accept or refuse the URL as the server does. (Only acceptance is
    # compared: URL() percent-encodes a non-ASCII path the server keeps.)
    js_whitespace = set(_page_whitespace([])["jsWhitespace"])
    candidates = sorted(js_whitespace | {code for code in range(0x110000) if chr(code).isspace()})
    assert {0x85, 0xFEFF} <= set(candidates)
    base = "http://lan-box:8081/v1"
    urls = [
        url for code in candidates
        for url in (chr(code) + base, base + chr(code), base[:-1] + chr(code) + base[-1])
    ]
    for url, (trimmed, page) in zip(urls, _page_whitespace(urls)["page"], strict=True):
        assert trimmed == url.strip(), repr(url)
        assert bool(page) == bool(normalize_custom_asr_url(url)), repr(url)


def _server_test_error_codes() -> set[str]:
    """Every error_code /test_asr_connectivity can return."""
    source = (ROOT / "main_routers/config_router/asr_connectivity.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'_failure\(\s*"([a-z_]+)"', source))
    table = re.search(r"_FAILURE_KIND_ERRORS[^=]*=\s*(\{.*?\n\})", source, re.S)
    assert table, "the failure-kind table moved"
    codes |= {code for code, _message in ast.literal_eval(table.group(1)).values()}
    assert {"key_required", "config_unreadable", "auth_failed"} <= codes, codes
    return codes


def test_every_test_error_the_server_returns_has_page_text():
    # A code the page does not know falls back to "the request failed", which
    # hides what actually went wrong (an unreadable config read as a missing
    # key was one). Each code needs the page's fallback and a locale string.
    script = (ROOT / "static/js/asr_slot_settings.js").read_text(encoding="utf-8")
    table = re.search(r"const ASR_SLOT_TEST_ERRORS = \{(.*?)\n\};", script, re.S)
    assert table, "the page's error table moved"
    page_codes = set(re.findall(r"^\s*([a-z_]+):", table.group(1), re.M))
    missing = _server_test_error_codes() - page_codes
    assert not missing, f"page has no text for {sorted(missing)}"
    for locale in sorted((ROOT / "static/locales").glob("*.json")):
        errors = json.loads(locale.read_text(encoding="utf-8"))["api"]["asrSlot"]["error"]
        assert page_codes <= set(errors), (locale.name, sorted(page_codes - set(errors)))
