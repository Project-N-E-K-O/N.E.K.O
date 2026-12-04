'use strict';

// Cat settings panel: the yarn ball weight slider reads the playground state
// layer on creation and on every expand, writes through setYarnMass on input,
// and is labelled through the settings.toggles.yarnMass i18n key.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const POPUP_PATH = path.join(ROOT, 'static/avatar/avatar-ui-popup.js');
const LOCALES = ['en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW'];

function makeNode(tag) {
  const listeners = new Map();
  const node = {
    tagName: tag.toUpperCase(),
    id: '',
    style: {},
    dataset: {},
    attributes: new Map(),
    children: [],
    setAttribute(k, v) { this.attributes.set(k, String(v)); },
    getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; },
    removeAttribute(k) { this.attributes.delete(k); },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    addEventListener(type, cb) { listeners.set(type, [...(listeners.get(type) || []), cb]); },
    dispatch(type) { (listeners.get(type) || []).forEach((cb) => cb({ type, target: node })); },
    querySelector() { return null; },
    closest() { return null; },
  };
  return node;
}

function find(root, predicate) {
  if (predicate(root)) return root;
  for (const child of root.children) {
    const found = find(child, predicate);
    if (found) return found;
  }
  return null;
}

function setup({ stored = null, withHost = true } = {}) {
  const body = makeNode('body');
  const host = {
    value: stored,
    writes: [],
    getYarnMass() { return this.value === null ? 0.65 : this.value; },
    setYarnMass(next) {
      const clamped = Math.max(0.2, Math.min(5, next));
      this.value = clamped;
      this.writes.push(next);
      return clamped;
    },
  };
  const translations = { 'settings.toggles.yarnMass': 'Yarn ball weight' };
  const context = {
    document: { body, head: makeNode('head'), createElement: makeNode, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] },
    console: { log() {}, warn() {}, error() {} },
    setTimeout, clearTimeout, Promise, Map, Set,
    t: (key) => translations[key] || key,
    nekoIdleCat1Playground: withHost ? host : undefined,
    nekoAutoGoodbye: undefined,
    nekoIdleCatAudio: undefined,
  };
  const windowListeners = new Map();
  context.addEventListener = (type, cb) => {
    windowListeners.set(type, [...(windowListeners.get(type) || []), cb]);
  };
  context.removeEventListener = (type, cb) => {
    windowListeners.set(type, (windowListeners.get(type) || []).filter((fn) => fn !== cb));
  };
  context.dispatchWindowEvent = (type, event = {}) => {
    (windowListeners.get(type) || []).slice().forEach((cb) => cb({ type, ...event }));
  };
  context.windowListenerCount = (type) => (windowListeners.get(type) || []).length;
  context.window = context;
  class FakeManager {}
  context.Live2DManager = FakeManager;
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(POPUP_PATH, 'utf8'), context, { filename: POPUP_PATH });
  vm.runInContext("AvatarPopupMixin.apply(Live2DManager.prototype, 'live2d');", context);
  let expandCalls = 0;
  FakeManager.prototype._createSidePanelContainer = () => {
    const container = makeNode('div');
    container._expand = () => { expandCalls += 1; };
    return container;
  };
  FakeManager.prototype._createSettingsToggleItem = () => makeNode('div');
  const panel = new FakeManager()._createCatSettingsSidePanel(makeNode('div'));
  const slider = find(panel, (node) => node.id === 'live2d-yarn-mass');
  return { panel, slider, host, context, expandCalls: () => expandCalls };
}

test('the yarn weight slider shows the default mass when nothing is stored', () => {
  const { slider } = setup();
  assert.ok(slider, 'slider exists');
  assert.equal(slider.type, 'range');
  assert.equal(slider.min, '0.2');
  assert.equal(slider.max, '5');
  assert.equal(slider.value, '0.65');
  const valueLabel = slider.parentNode.children[0].children[1];
  assert.equal(valueLabel.textContent, '0.65');
});

test('the yarn weight slider reads the stored mass and writes changes through the state layer', () => {
  const { slider, host } = setup({ stored: 2.5 });
  assert.equal(slider.value, '2.5');
  slider.value = '3.15';
  slider.dispatch('input');
  assert.deepEqual(host.writes, [3.15]);
  assert.equal(host.value, 3.15);
  assert.equal(slider.parentNode.children[0].children[1].textContent, '3.15');
});

test('expanding the panel re-reads the mass written by another entry and still expands', () => {
  const { panel, slider, host, expandCalls } = setup({ stored: 1 });
  host.value = 4;
  panel._expand();
  assert.equal(slider.value, '4');
  assert.equal(slider.parentNode.children[0].children[1].textContent, '4.00');
  assert.equal(expandCalls(), 1);
});

test('an open panel follows a weight change made in another window', () => {
  const { slider, host, context } = setup({ stored: 1 });
  host.value = 3.5;
  context.dispatchWindowEvent('storage', { key: 'some.other.key' });
  assert.equal(slider.value, '1', 'unrelated keys do not refresh the slider');
  context.dispatchWindowEvent('storage', { key: 'neko.gravityCat.yarnMass' });
  assert.equal(slider.value, '3.5');
  assert.equal(slider.parentNode.children[0].children[1].textContent, '3.50');
  // Once the slider is detached the listener removes itself.
  const listenersBefore = context.windowListenerCount('storage');
  slider.isConnected = false;
  host.value = 1.5;
  context.dispatchWindowEvent('storage', { key: 'neko.gravityCat.yarnMass' });
  assert.equal(slider.value, '3.5');
  assert.equal(context.windowListenerCount('storage'), listenersBefore - 1);
});

test('the slider is labelled through i18n, and every locale ships the key', () => {
  const { slider } = setup();
  const label = slider.parentNode.children[0].children[0];
  assert.equal(label.textContent, 'Yarn ball weight');
  assert.equal(label.getAttribute('data-i18n'), 'settings.toggles.yarnMass');
  assert.equal(slider.getAttribute('aria-label'), 'Yarn ball weight');
  assert.equal(slider.getAttribute('data-i18n-aria'), 'settings.toggles.yarnMass');
  for (const locale of LOCALES) {
    const data = JSON.parse(fs.readFileSync(path.join(ROOT, 'static/locales', `${locale}.json`), 'utf8'));
    const text = data.settings && data.settings.toggles && data.settings.toggles.yarnMass;
    assert.ok(typeof text === 'string' && text.trim().length > 0, `${locale} has settings.toggles.yarnMass`);
  }
});

test('without the playground state layer the panel is built without the slider', () => {
  const { panel, slider, expandCalls } = setup({ withHost: false });
  assert.equal(slider, null);
  panel._expand();
  assert.equal(expandCalls(), 1);
});
