"""updatePageTexts() must not wipe child elements of a [data-i18n] node.

The Steam workshop consent line embeds an <a> inside a translated div, and the
memory browser buttons wrap their label in a <span>.  Assigning ``textContent``
on such a node (the old behaviour) deletes the link / span, so the agreement
link disappears and the buttons lose their text node.  The new contract:
- no element children  -> textContent is still replaced;
- direct text nodes    -> only the meaningful text node is rewritten,
                          leading/trailing whitespace preserved;
- child-only content   -> the first text-bearing child that does not declare
                          its own data-i18n is updated recursively;
- nothing writable     -> warn and leave the subtree untouched.

The whole static/i18n-i18next.js bootstrap runs in a node vm with the vendored
i18next, a fake HTTP backend and a fake document, so this exercises the real
``updatePageTexts`` rather than a copy of the helper.
"""

import json
import shutil
from pathlib import Path

import pytest

from tests.node_harness import run_node_script


PROJECT_ROOT = Path(__file__).resolve().parents[2]

HARNESS = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const root = __ROOT__;

class FakeText {
  constructor(value) { this.nodeType = 3; this.nodeValue = String(value); }
  get textContent() { return this.nodeValue; }
}

class FakeElement {
  constructor(tagName) {
    this.nodeType = 1;
    this.tagName = String(tagName).toUpperCase();
    this.attributes = {};
    this.children = [];
    this.childNodes = [];
    this.className = '';
    this.classList = { add() {}, remove() {}, contains: () => false };
    this.style = {};
    this.hidden = false;
    this.value = '';
    this.placeholder = '';
    this.title = '';
    this.alt = '';
    this.textContentValue = '';
  }
  get textContent() {
    if (this.childNodes.length === 0) return this.textContentValue;
    return this.childNodes.map((node) => (node.nodeType === 3 ? node.nodeValue : node.textContent)).join('');
  }
  set textContent(value) {
    this.textContentValue = String(value);
    this.childNodes = [];
    this.children = [];
  }
  appendChild(node) {
    node.parentNode = this;
    this.childNodes.push(node);
    if (node.nodeType === 1) this.children.push(node);
    return node;
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === 'class') this.className = String(value);
  }
  hasAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name); }
  removeAttribute(name) { delete this.attributes[name]; }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  focus() {}
  select() {}
}

const linkNode = new FakeElement('div');
linkNode.setAttribute('data-i18n', 'steam.workshopAgreementText');
const linkText = new FakeText('\n  点击“上传”即表示您同意 Steam 创意工坊服务条款：\n');
const anchor = new FakeElement('a');
anchor.setAttribute('href', 'https://steamcommunity.com/sharedfiles/workshoplegalagreement');
anchor.appendChild(new FakeText('创意工坊法律协议'));
linkNode.appendChild(linkText);
linkNode.appendChild(anchor);

const buttonNode = new FakeElement('button');
buttonNode.setAttribute('data-i18n', 'memory.save');
const span = new FakeElement('span');
span.appendChild(new FakeText('保存'));
buttonNode.appendChild(span);

const plainNode = new FakeElement('div');
plainNode.setAttribute('data-i18n', 'plain.key');
plainNode.appendChild(new FakeText('旧文本'));

// 有子元素、子元素又无可写文本：必须原样保留并只 warn，不能把子元素抹掉。
const emptyChildNode = new FakeElement('div');
emptyChildNode.setAttribute('data-i18n', 'plain.key');
const icon = new FakeElement('span');
emptyChildNode.appendChild(icon);

const nodes = [linkNode, buttonNode, plainNode, emptyChildNode];

const documentElement = { lang: '' };
const body = new FakeElement('body');
const head = new FakeElement('head');

const documentStub = {
  readyState: 'complete',
  documentElement,
  head,
  body,
  title: '',
  activeElement: null,
  createElement: (tag) => new FakeElement(tag),
  createTextNode: (value) => new FakeText(value),
  querySelectorAll: (selector) => (selector === '[data-i18n]' ? nodes.slice() : []),
  querySelector: () => null,
  getElementById: () => null,
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent() { return true; },
};

const errors = [];
const warnings = [];
const sandbox = {
  console: {
    log() {}, info() {}, debug() {},
    warn: (...args) => warnings.push(args.map(String).join(' ')),
    error: (...args) => errors.push(args.map(String).join(' ')),
  },
  setTimeout, clearTimeout,
  setInterval: () => 0,
  clearInterval() {},
  Promise, Map, Set, JSON, Object, Array, Error, URL, URLSearchParams,
  AbortController, AbortSignal: { timeout: () => new AbortController().signal },
  navigator: { language: 'zh-CN', languages: ['zh-CN'] },
  location: { search: '', pathname: '/', href: 'http://127.0.0.1/' },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
  fetch: async (url) => {
    const target = String(url);
    const locale = /\/static\/locales\/([^.]+)\.json/.exec(target);
    const body = locale
      ? { steam: { workshopAgreementText: 'CLICK-UPLOAD' }, memory: { save: 'SAVE-IT' }, plain: { key: 'PLAIN' } }
      : { success: true, i18n_language: 'zh-CN' };
    return { ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body), url: target };
  },
  document: documentStub,
  addEventListener() {},
  removeEventListener() {},
  HTMLImageElement: class {},
  HTMLElement: class {},
  Element: class {},
  Node: class {},
  MutationObserver: class { observe() {} disconnect() {} },
  dispatchEvent: () => true,
};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;
vm.createContext(sandbox);

vm.runInContext(fs.readFileSync(path.join(root, 'static/libs/i18next.min.js'), 'utf8'), sandbox);
sandbox.i18nextHttpBackend = vm.runInContext(`
  class FakeHttpBackend {
    constructor() { this.type = 'backend'; }
    init() {}
    read(lng, ns, cb) { setTimeout(() => cb(null, __BUNDLE__), 0); }
  }
  FakeHttpBackend.type = 'backend';
  __BUNDLE__ = { steam: { workshopAgreementText: 'CLICK-UPLOAD' }, memory: { save: 'SAVE-IT' }, plain: { key: 'PLAIN' } };
  FakeHttpBackend;
`, sandbox);
vm.runInContext(fs.readFileSync(path.join(root, 'static/i18n-i18next.js'), 'utf8'), sandbox);

(async () => {
  const report = { errors };
  for (let i = 0; i < 100 && typeof sandbox.updatePageTexts !== 'function'; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 30));
  }
  report.exported = typeof sandbox.updatePageTexts === 'function';
  report.debug = {
    backend: typeof sandbox.i18nextHttpBackend,
    i18next: typeof sandbox.i18next,
    initialized: !!(sandbox.i18next && sandbox.i18next.isInitialized),
    language: sandbox.i18next && sandbox.i18next.language,
    hasBundle: !!(sandbox.i18next && sandbox.i18next.hasResourceBundle && sandbox.i18next.hasResourceBundle(sandbox.i18next.language, 'translation')),
    tProbe: typeof sandbox.t === 'function' ? sandbox.t('plain.key') : typeof sandbox.t,
    errors: errors.slice(0, 5),
    warnings: warnings.slice(0, 5),
  };
  if (report.exported) {
    sandbox.updatePageTexts();
    report.link = {
      children: linkNode.children.length,
      anchorHref: anchor.getAttribute('href'),
      anchorText: anchor.textContent,
      firstTextNode: linkNode.childNodes[0].nodeValue,
      text: linkNode.textContent,
    };
    report.button = {
      children: buttonNode.children.length,
      spanText: span.textContent,
      text: buttonNode.textContent,
    };
    report.plain = { text: plainNode.textContent };
    report.emptyChild = { children: emptyChildNode.children.length };
  }
  console.log(JSON.stringify(report));
  process.exit(0);
})();
"""


@pytest.fixture(scope="module")
def node_path():
    executable = shutil.which("node")
    if not executable:
        pytest.skip("node is required for browser runtime harnesses")
    return executable


def _run(node_path):
    script = HARNESS.replace("__ROOT__", json.dumps(str(PROJECT_ROOT)))
    result = run_node_script(
        node_path,
        script,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


@pytest.mark.unit
def test_update_page_texts_preserves_embedded_link(node_path):
    report = _run(node_path)
    assert report["exported"] is True, report

    link = report["link"]
    assert link["children"] == 1
    assert link["anchorHref"] == "https://steamcommunity.com/sharedfiles/workshoplegalagreement"
    assert link["anchorText"] == "创意工坊法律协议"
    assert "CLICK-UPLOAD" in link["text"]
    # 直接文本节点被替换，首尾空白保留。
    assert link["firstTextNode"].startswith("\n  CLICK-UPLOAD")
    assert link["firstTextNode"].endswith("\n")


@pytest.mark.unit
def test_update_page_texts_updates_child_only_button_label(node_path):
    report = _run(node_path)
    button = report["button"]
    assert button["children"] == 1
    assert button["spanText"] == "SAVE-IT"
    assert button["text"] == "SAVE-IT"


@pytest.mark.unit
def test_update_page_texts_still_replaces_text_only_nodes(node_path):
    report = _run(node_path)
    assert report["plain"]["text"] == "PLAIN"


@pytest.mark.unit
def test_update_page_texts_keeps_children_when_nothing_is_writable(node_path):
    report = _run(node_path)
    assert report["emptyChild"]["children"] == 1
    assert any("跳过含子元素" in line for line in report["debug"]["warnings"]), report["debug"]