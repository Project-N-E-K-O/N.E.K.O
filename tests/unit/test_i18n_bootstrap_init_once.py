"""i18n bootstrap must initialize i18next only once.

static/i18n-i18next.js has a 10 second safety net that force-initializes
i18next when ``window.t`` is still undefined.  On a slow start the first
initialization is merely still loading at that point; initializing a second
time swaps i18next's resource store, the first load lands in the old store,
both init callbacks then miss the bundle and export the fallback ``t()``
(two identical "resources failed" console errors), and the page shows raw
keys for the rest of the session.

These tests run the whole bootstrap in a node vm with the vendored i18next,
a fake HTTP backend and a fake clock.  Each checkpoint reports what
``window.t('probe')`` returns, how many backend reads happened, how many
``localechange`` events were dispatched so far and what ``window.i18n`` is
(undefined, a plain fallback object, or the real i18next).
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
const scenario = __SCENARIO__;

let now = 0;
let seq = 0;
const timers = [];
const setTimeoutF = (fn, ms = 0, ...args) => {
  const id = ++seq;
  timers.push({ id, at: now + Math.max(0, Number(ms) || 0), fn, args });
  return id;
};
const clearTimeoutF = (id) => {
  const i = timers.findIndex((t) => t.id === id);
  if (i >= 0) timers.splice(i, 1);
};
const flush = async () => { for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r)); };
async function advanceTo(end) {
  for (;;) {
    await flush();
    timers.sort((a, b) => a.at - b.at || a.id - b.id);
    const next = timers[0];
    if (!next || next.at > end) break;
    timers.shift();
    now = next.at;
    next.fn(...next.args);
  }
  now = end;
  await flush();
}

const errors = [];
const backendReads = [];
const localeChanges = [];
const unhandled = [];
process.on('unhandledRejection', (reason) => { unhandled.push(String(reason && reason.message || reason)); });
const listeners = {};
const scriptLoads = new Set();
const elementStub = () => ({ setAttribute() {}, appendChild() {}, style: {}, classList: { add() {}, remove() {}, contains: () => false } });
const sandbox = {
  console: {
    log() {}, info() {}, debug() {}, warn() {},
    error: (...a) => errors.push(a.map(String).join(' ')),
  },
  setTimeout: setTimeoutF,
  clearTimeout: clearTimeoutF,
  setInterval: () => 0,
  clearInterval() {},
  Promise, Map, Set, JSON, Object, Array, Error, URL, URLSearchParams, AbortController,
  AbortSignal: { timeout: () => new AbortController().signal },
  navigator: { language: 'zh-CN', languages: ['zh-CN'] },
  location: { search: '', pathname: '/', href: 'http://127.0.0.1/' },
  localStorage: {
    getItem: () => null,
    setItem() { if (scenario.storageThrows) throw new Error('storage disabled'); },
    removeItem() {},
  },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
  fetch: async (url) => {
    const target = String(url);
    const locale = /\/static\/locales\/([^.]+)\.json/.exec(target);
    const body = locale
      ? { probe: 'manual-' + locale[1] }
      : { success: true, i18n_language: 'zh-CN' };
    return { ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body), url: target };
  },
  document: {
    readyState: 'complete',
    documentElement: { lang: '' },
    head: { appendChild() {} },
    body: elementStub(),
    createElement: elementStub,
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
    // Script load is captured by document. It never reaches window.
    addEventListener(type, fn, capture) {
      if (type === 'load' && capture === true) scriptLoads.add(fn);
    },
    removeEventListener(type, fn, capture) {
      if (type === 'load' && capture === true) scriptLoads.delete(fn);
    },
  },
  addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
  removeEventListener() {},
  HTMLImageElement: class {},
  HTMLElement: class {},
  Element: class {},
  Node: class {},
  MutationObserver: class { observe() {} disconnect() {} },
  dispatchEvent: (event) => {
    if (event.type === 'localechange') localeChanges.push(now);
    (listeners[event.type] || []).forEach((fn) => fn(event));
    return true;
  },
};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;
vm.createContext(sandbox);

vm.runInContext(fs.readFileSync(path.join(root, 'static/libs/i18next.min.js'), 'utf8'), sandbox);
sandbox.__backend = { delay: scenario.backendDelay || 0, reads: backendReads };
vm.runInContext(`
  class FakeHttpBackend {
    constructor() { this.type = 'backend'; }
    init() {}
    read(lng, ns, cb) {
      __backend.reads.push(lng);
      setTimeout(() => cb(null, { probe: 'translated-' + lng }), __backend.delay);
    }
  }
  FakeHttpBackend.type = 'backend';
  __backend.cls = FakeHttpBackend;
`, sandbox);
if (scenario.backendVanishes) {
  // Present when the dependency check looks, gone by the time initI18next
  // checks again: drives initI18next into its manual-loading branch.
  let looks = 0;
  Object.defineProperty(sandbox, 'i18nextHttpBackend', {
    configurable: true,
    get: () => (looks++ === 0 ? sandbox.__backend.cls : undefined),
  });
} else {
  sandbox.i18nextHttpBackend = sandbox.__backend.cls;
}
vm.runInContext(fs.readFileSync(path.join(root, 'static/i18n-i18next.js'), 'utf8'), sandbox);

(async () => {
  const report = { checkpoints: {} };
  for (const at of scenario.checkpoints) {
    await advanceTo(at);
    if (at === scenario.decoderAt) {
      const src = '/static/libs/ogg-opus-decoder.min.js?v=test';
      const script = { tagName: 'SCRIPT', src: 'http://127.0.0.1' + src, getAttribute: key => key === 'src' ? src : null };
      sandbox.Worker = class {};
      sandbox.document.getElementsByTagName = tag => tag === 'script' ? [script] : [];
      sandbox.document.currentScript = script;
      vm.runInContext(fs.readFileSync(path.join(root, 'static/libs/ogg-opus-decoder.min.js'), 'utf8'), sandbox);
      sandbox.document.currentScript = null;
      for (const listener of scriptLoads) listener({ type: 'load', target: script });
      const decoder = new sandbox['ogg-opus-decoder'].OggOpusDecoder();
      await decoder.ready;
      await decoder.free();
      report.decoderReady = true;
    }
    report.checkpoints[at] = {
      t: typeof sandbox.t === 'function' ? sandbox.t('probe') : typeof sandbox.t,
      reads: backendReads.length,
      localeChanges: localeChanges.length,
      i18n: sandbox.i18n === undefined ? 'undefined' : (typeof sandbox.i18n.on === 'function' ? 'i18next' : 'plain'),
    };
    if (scenario.withDefaults && typeof sandbox.t === 'function') {
      report.checkpoints[at].tDefaults = [
        sandbox.t('probe', 'plain default'),
        sandbox.t('probe', { defaultValue: 'n={{n}} m={{- m}} deep={{ a.b }} x={{x}}', n: 3, m: '<b>', a: { b: 'ok' } }),
        sandbox.t('probe'),
      ];
    }
  }
  report.hasBundle = typeof sandbox.i18next.hasResourceBundle === 'function'
    && sandbox.i18next.hasResourceBundle('zh-CN', 'translation');
  report.i18nErrors = errors.filter((e) => e.includes('[i18n]')).map((e) => e.split(':')[0]);
  report.unhandled = unhandled;
  process.stdout.write(JSON.stringify(report));
})().catch((error) => {
  console.error(error && error.stack ? error.stack : error);
  process.exitCode = 1;
});
"""


@pytest.fixture(scope="module")
def node_path():
    executable = shutil.which("node")
    if not executable:
        pytest.skip("node is required for browser runtime harnesses")
    return executable


def _run(node_path, **scenario):
    script = HARNESS.replace("__ROOT__", json.dumps(str(PROJECT_ROOT)))
    script = script.replace("__SCENARIO__", json.dumps(scenario))
    result = run_node_script(
        node_path,
        script,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _at(report, ms):
    return report["checkpoints"][str(ms)]


@pytest.mark.unit
def test_slow_first_init_is_not_initialized_twice(node_path):
    report = _run(node_path, backendDelay=12_000, checkpoints=[10_500, 31_000])
    # At 10.5s the safety net only hands out a temporary fallback t(): it does
    # not announce it (waiters treat the first localechange as final) and
    # leaves window.i18n undefined (callers call .on/.t on any window.i18n).
    assert _at(report, 10_500) == {"t": "probe", "reads": 1, "localeChanges": 0, "i18n": "undefined"}
    # The first initialization then completes, replaces it and announces once;
    # the 30s final deadline does not fire afterwards.
    assert _at(report, 31_000) == {"t": "translated-zh-CN", "reads": 1, "localeChanges": 1, "i18n": "i18next"}
    assert report["hasBundle"] is True
    assert report["i18nErrors"] == []
    assert report["unhandled"] == []


@pytest.mark.unit
def test_fast_init_is_untouched_by_the_safety_net(node_path):
    report = _run(node_path, backendDelay=300, checkpoints=[1_000, 31_000])
    assert _at(report, 1_000) == {"t": "translated-zh-CN", "reads": 1, "localeChanges": 1, "i18n": "i18next"}
    assert _at(report, 31_000) == {"t": "translated-zh-CN", "reads": 1, "localeChanges": 1, "i18n": "i18next"}
    assert report["i18nErrors"] == []


@pytest.mark.unit
def test_missing_backend_falls_through_to_manual_loading(node_path):
    # The backend is there for the dependency check but gone when initI18next
    # looks again, so initI18next has to run manual loading itself without
    # being stopped by its own one-shot claim.
    report = _run(node_path, backendVanishes=True, checkpoints=[1_000, 31_000])
    assert _at(report, 1_000) == {"t": "manual-zh-CN", "reads": 0, "localeChanges": 1, "i18n": "i18next"}
    assert _at(report, 31_000) == {"t": "manual-zh-CN", "reads": 0, "localeChanges": 1, "i18n": "i18next"}
    assert report["i18nErrors"] == []


@pytest.mark.unit
def test_language_lookup_failure_ends_in_a_final_fallback(node_path):
    # getInitialLanguage writes localStorage; with storage disabled it throws.
    # The claimed initialization must end in the final fallback right away
    # instead of dying as an unhandled rejection.
    report = _run(node_path, storageThrows=True, backendDelay=300, checkpoints=[1_000, 31_000])
    assert _at(report, 1_000) == {"t": "probe", "reads": 0, "localeChanges": 1, "i18n": "plain"}
    assert _at(report, 31_000) == {"t": "probe", "reads": 0, "localeChanges": 1, "i18n": "plain"}
    assert report["i18nErrors"] == ["[i18n] Fatal error during initialization"]
    assert report["unhandled"] == []


@pytest.mark.unit
def test_hung_request_ends_in_a_final_fallback_at_30s(node_path):
    # The locale request never answers (the HTTP backend has no timeout).
    # Before 30s only the temporary t() exists and nothing is announced; at
    # 30s the final fallback is exported and announced once, so waiters that
    # only listen for one localechange (toast.html) stop waiting.
    report = _run(node_path, backendDelay=10**9, checkpoints=[29_000, 30_500, 600_000])
    assert _at(report, 29_000) == {"t": "probe", "reads": 1, "localeChanges": 0, "i18n": "undefined"}
    assert _at(report, 30_500) == {"t": "probe", "reads": 1, "localeChanges": 1, "i18n": "plain"}
    assert _at(report, 600_000) == {"t": "probe", "reads": 1, "localeChanges": 1, "i18n": "plain"}
    assert report["i18nErrors"] == [
        "[i18n] Initialization did not finish within 30s, using fallback functions"
    ]


@pytest.mark.unit
def test_resources_after_the_deadline_still_replace_the_fallback(node_path):
    report = _run(node_path, backendDelay=40_000, checkpoints=[30_500, 41_000])
    assert _at(report, 30_500) == {"t": "probe", "reads": 1, "localeChanges": 1, "i18n": "plain"}
    assert _at(report, 41_000) == {"t": "translated-zh-CN", "reads": 1, "localeChanges": 2, "i18n": "i18next"}
    assert report["hasBundle"] is True


FALLBACK_DEFAULTS = ["plain default", "n=3 m=<b> deep=ok x={{x}}", "probe"]


@pytest.mark.unit
def test_fallback_t_uses_the_callers_default_text(node_path):
    # Many callers pass a default text (a string second argument, or
    # defaultValue with {{placeholders}}) the way i18next.t takes it.  Both the
    # temporary fallback (10s to 30s) and the final one (after 30s) return it
    # instead of the raw key; without a default the key is still returned.
    report = _run(node_path, backendDelay=10**9, withDefaults=True, checkpoints=[10_500, 30_500])
    assert _at(report, 10_500)["tDefaults"] == FALLBACK_DEFAULTS
    assert _at(report, 30_500)["tDefaults"] == FALLBACK_DEFAULTS


@pytest.mark.unit
def test_failed_init_fallback_t_uses_the_callers_default_text(node_path):
    report = _run(node_path, storageThrows=True, withDefaults=True, checkpoints=[1_000])
    assert _at(report, 1_000)["tDefaults"] == FALLBACK_DEFAULTS


@pytest.mark.unit
def test_translated_t_ignores_default_text(node_path):
    report = _run(node_path, backendDelay=300, withDefaults=True, checkpoints=[1_000])
    assert _at(report, 1_000)["tDefaults"] == ["translated-zh-CN"] * 3


@pytest.mark.unit
@pytest.mark.parametrize("decoder_at", [0, 1000])
def test_loading_classic_opus_decoder_preserves_the_translator(node_path, decoder_at):
    # A cold chat page can accept input before i18next resolves. The decoder's
    # top-level var t must never replace either the missing or the ready translator.
    report = _run(node_path, backendDelay=300, decoderAt=decoder_at, checkpoints=[0, 1000])
    assert report["decoderReady"] is True
    assert _at(report, 0)["t"] == "undefined"
    assert _at(report, 1000)["t"] == "translated-zh-CN"
    assert _at(report, 1000)["localeChanges"] == 1
    assert report["unhandled"] == []
