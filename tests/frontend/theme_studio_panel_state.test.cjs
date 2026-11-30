const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../..');
const materialsSource = fs.readFileSync(path.join(root, 'static/theme-studio/materials.js'), 'utf8');
const appSource = fs.readFileSync(path.join(root, 'static/theme-studio/app.js'), 'utf8');
const loaderSource = fs.readFileSync(path.join(root, 'static/theme-studio/loader/neko-theme-studio.js'), 'utf8');

function createMiniDom() {
  const byIdRegistry = new Map();
  const docListeners = new Map();

  function makeClassList(node) {
    const tokens = new Set();
    const syncClass = () => {
      node._className = Array.from(tokens).join(' ');
    };
    return {
      add(...names) {
        for (const n of names) if (n) tokens.add(String(n));
        syncClass();
      },
      remove(...names) {
        for (const n of names) tokens.delete(String(n));
        syncClass();
      },
      toggle(name, force) {
        const key = String(name);
        const next = force === undefined ? !tokens.has(key) : !!force;
        if (next) tokens.add(key);
        else tokens.delete(key);
        syncClass();
        return next;
      },
      contains(name) {
        return tokens.has(String(name));
      },
      _replaceFromString(str) {
        tokens.clear();
        for (const part of String(str || '').split(/\s+/)) {
          if (part) tokens.add(part);
        }
        syncClass();
      },
    };
  }

  function createNode(tagName, nodeType = 1) {
    const listeners = new Map();
    const attrs = new Map();
    const style = {
      setProperty(k, v) { this[k] = String(v); },
      removeProperty(k) { delete this[k]; },
    };
    const node = {
      nodeType,
      tagName: String(tagName || '').toUpperCase(),
      children: [],
      parentNode: null,
      dataset: {},
      style,
      value: '',
      checked: false,
      disabled: false,
      hidden: false,
      _id: '',
      _className: '',
      _text: '',
      get id() { return this._id; },
      set id(val) {
        if (this._id && byIdRegistry.get(this._id) === this) byIdRegistry.delete(this._id);
        this._id = String(val || '');
        if (this._id) byIdRegistry.set(this._id, this);
      },
      get className() { return this._className; },
      set className(val) { this.classList._replaceFromString(val); },
      get firstChild() { return this.children[0] || null; },
      get textContent() {
        if (this.nodeType === 3) return this._text;
        if (!this.children.length) return this._text;
        return this.children.map((c) => c.textContent).join('');
      },
      set textContent(val) {
        if (this.nodeType === 3) {
          this._text = String(val ?? '');
          return;
        }
        this.children.length = 0;
        this._text = String(val ?? '');
      },
      appendChild(child) {
        if (!child) return child;
        child.parentNode = this;
        this.children.push(child);
        return child;
      },
      removeChild(child) {
        const idx = this.children.indexOf(child);
        if (idx >= 0) {
          this.children.splice(idx, 1);
          child.parentNode = null;
        }
        return child;
      },
      insertBefore(child, ref) {
        const idx = ref ? this.children.indexOf(ref) : -1;
        child.parentNode = this;
        if (idx >= 0) this.children.splice(idx, 0, child);
        else this.children.push(child);
        return child;
      },
      setAttribute(name, value) {
        const key = String(name);
        const val = String(value);
        attrs.set(key, val);
        if (key === 'id') this.id = val;
        if (key === 'class') this.className = val;
      },
      getAttribute(name) {
        return attrs.has(String(name)) ? attrs.get(String(name)) : null;
      },
      removeAttribute(name) {
        attrs.delete(String(name));
      },
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type).add(fn);
      },
      removeEventListener(type, fn) {
        const set = listeners.get(type);
        if (set) set.delete(fn);
      },
      dispatchEvent(event) {
        const ev = event && typeof event === 'object' ? event : { type: String(event) };
        ev.target = ev.target || this;
        ev.currentTarget = this;
        if (typeof ev.preventDefault !== 'function') ev.preventDefault = () => {};
        if (typeof ev.stopPropagation !== 'function') ev.stopPropagation = () => {};
        const set = listeners.get(ev.type);
        if (set) {
          for (const fn of Array.from(set)) fn.call(this, ev);
        }
        return true;
      },
      click() {
        this.dispatchEvent({ type: 'click' });
      },
      contains(other) {
        if (other === this) return true;
        return this.children.some((c) => c.contains && c.contains(other));
      },
      closest() { return null; },
      getBoundingClientRect() { return { left: 0, top: 0, width: 100, height: 100 }; },
    };
    node.classList = makeClassList(node);
    return node;
  }

  function findDescendants(rootNode, predicate, out = []) {
    for (const child of rootNode.children || []) {
      if (predicate(child)) out.push(child);
      findDescendants(child, predicate, out);
    }
    return out;
  }

  const document = {
    readyState: 'loading',
    activeElement: null,
    body: createNode('body'),
    documentElement: { lang: 'zh-CN' },
    createElement(tag) { return createNode(tag, 1); },
    createTextNode(text) {
      const node = createNode('#text', 3);
      node._text = String(text ?? '');
      return node;
    },
    getElementById(id) {
      return byIdRegistry.get(String(id)) || null;
    },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, new Set());
      docListeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      const set = docListeners.get(type);
      if (set) set.delete(fn);
    },
    hasFocus() { return true; },
  };

  return { document, createNode, findDescendants, docListeners };
}

function makePresetSpecParams(blurVal) {
  return {
    global: { blur: blurVal },
    lighting: {},
    refraction: {},
    surface: {},
    animation: {},
  };
}

function makeBaseMaterials(blurVal, customPresets) {
  return {
    version: 1,
    enabled: true,
    preset: 'custom',
    quality: 'balanced',
    lock: false,
    ...makePresetSpecParams(blurVal),
    dark: {},
    components: {},
    custom_presets: customPresets,
  };
}

function createStudioHarness(initialMaterials, options = {}) {
  const { document, createNode, findDescendants, docListeners } = createMiniDom();

  const materialsRoot = createNode('div');
  materialsRoot.id = 'materials-root';

  const themeNameInput = createNode('input');
  themeNameInput.id = 'theme-name';
  const themeEnabledInput = createNode('input');
  themeEnabledInput.id = 'theme-enabled';
  const metaNameNode = createNode('span');
  metaNameNode.id = 'meta-name';
  const metaUpdatedNode = createNode('span');
  metaUpdatedNode.id = 'meta-updated';

  const winListeners = new Map();
  let customEntryHandler = options.entryHandler || null;
  const windowObj = {
    location: { origin: 'http://127.0.0.1:48911', pathname: '/theme_studio', search: '' },
    document,
    i18n: { isInitialized: true },
    __NTS_PANEL_BOOTED__: true,
    showPrompt: options.showPrompt || null,
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, new Set());
      winListeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      const set = winListeners.get(type);
      if (set) set.delete(fn);
    },
    NekoPanel: {
      call(entryId, args) {
        if (entryId === 'material_spec') {
          return Promise.resolve({
            version: 1,
            params: [
              { key: 'blur', section: 'global', kind: 'px', min: 0, max: 60, default: 22, label: '模糊半径' },
              ...(options.extraParams || []),
            ],
            presets: {
              clear: { label: '清透', desc: 'Clear', ...makePresetSpecParams(14) },
            },
            quality: [{ id: 'balanced', label: '均衡' }],
            current: JSON.parse(JSON.stringify(initialMaterials)),
            ...(options.specExtra || {}),
          });
        }
        if (entryId === 'preview_materials') {
          return Promise.resolve({ vars: {}, warnings: [] });
        }
        if (customEntryHandler) {
          const handled = customEntryHandler(entryId, args);
          if (handled !== undefined) return Promise.resolve(handled);
        }
        return Promise.resolve({});
      },
      toast() {},
    },
  };
  windowObj.window = windowObj;
  windowObj.top = windowObj;

  let nextTimerId = 1;
  let fetchHandler = async () => ({
    ok: true,
    status: 200,
    async json() { return { ok: true, result: {} }; },
  });
  const context = vm.createContext({
    window: windowObj,
    document,
    navigator: { clipboard: null },
    fetch(url, opts) { return fetchHandler(url, opts); },
    AbortController: typeof AbortController !== 'undefined' ? AbortController : undefined,
    localStorage: {
      _data: new Map(),
      getItem(k) { return this._data.has(k) ? this._data.get(k) : null; },
      setItem(k, v) { this._data.set(k, String(v)); },
      removeItem(k) { this._data.delete(k); },
    },
    setTimeout() { return nextTimerId++; },
    clearTimeout() {},
    setInterval() { return nextTimerId++; },
    clearInterval() {},
    console,
    Promise,
    JSON,
    Object,
    Array,
    String,
    Number,
    Boolean,
    Math,
    Date,
    RegExp,
    Error,
    isFinite,
    parseFloat,
    parseInt,
    encodeURIComponent,
  });

  vm.runInContext(appSource, context, { filename: 'static/theme-studio/app.js' });
  const beforeMatHandlers = new Set(docListeners.get('DOMContentLoaded') || []);
  vm.runInContext(materialsSource, context, { filename: 'static/theme-studio/materials.js' });
  const matDomHandlers = Array.from(docListeners.get('DOMContentLoaded') || [])
    .filter((fn) => !beforeMatHandlers.has(fn));

  return {
    window: windowObj,
    revertMode: context.revertMode,
    initQuickPresets: context.initQuickPresets,
    document,
    materialsRoot,
    themeNameInput,
    themeEnabledInput,
    metaNameNode,
    metaUpdatedNode,
    findDescendants,
    createNode,
    setFetchHandler(fn) { fetchHandler = fn; },
    async bootMaterials() {
      for (const fn of matDomHandlers) fn();
      await new Promise((resolve) => setImmediate(resolve));
    },
  };
}

test('submitPayload submits only added/edited custom_presets and keepEdits sync reconciles concurrent changes', async () => {
  const basePresets = {
    DeletedByB: makePresetSpecParams(10),
    EditedByB: makePresetSpecParams(12),
    EditedByA: makePresetSpecParams(16),
  };
  const initial = makeBaseMaterials(18, basePresets);
  const input = { mode: 'custom', blur: 18, opacity: 0.6 };
  initial.components = { input: { ...input } };
  const harness = createStudioHarness(initial, {
    specExtra: { components: [{ id: 'input', label: 'Input' }], component_params: ['blur'] },
  });
  await harness.bootMaterials();

  const { NekoMaterials, __ntsPanel } = harness.window;
  NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });
  assert.equal(NekoMaterials.isDirty(), false);

  const clickTab = (label) => {
    const nav = harness.document.getElementById('mt-tabs');
    const tab = nav.children.find((b) => b.textContent === label);
    assert.ok(tab, `missing tab ${label}`);
    tab.click();
  };

  // Modify blur via the base tab slider control.
  clickTab('基础材质');
  const pane = harness.document.getElementById('mt-pane');
  const rangeInput = harness.findDescendants(pane, (n) => n.tagName === 'INPUT' && n.getAttribute('type') === 'range')[0];
  assert.ok(rangeInput, 'expected blur range input');
  rangeInput.value = '26';
  rangeInput.dispatchEvent({ type: 'input' });
  assert.equal(NekoMaterials.isDirty(), true);

  // Add a brand-new custom preset AddedByA on the presets tab.
  clickTab('预设与画质');
  const saveCustomPreset = (name) => {
    const input = harness.document.getElementById('mt-preset-name');
    const saveRow = input.parentNode;
    const saveBtn = saveRow.children.find((n) => n.tagName === 'BUTTON');
    input.value = name;
    saveBtn.click();
  };
  saveCustomPreset('AddedByA');

  // Edit blur again and overwrite local draft preset EditedByA so it differs from BASELINE.
  clickTab('基础材质');
  const rangeAgain = harness.findDescendants(pane, (n) => n.tagName === 'INPUT' && n.getAttribute('type') === 'range')[0];
  rangeAgain.value = '29';
  rangeAgain.dispatchEvent({ type: 'input' });
  clickTab('预设与画质');
  saveCustomPreset('EditedByA');

  // submitPayload includes ONLY AddedByA and EditedByA; DeletedByB and EditedByB are excluded.
  const payload = NekoMaterials.submitPayload();
  assert.deepEqual(Object.keys(payload.custom_presets).sort(), ['AddedByA', 'EditedByA']);
  assert.equal(payload.custom_presets.EditedByA.global.blur, 29);
  assert.equal(payload.global.blur, 29);

  // currentMaterialsPayload() delegates to submitPayload(), whereas snapshot() keeps the full library.
  const panelPayload = __ntsPanel.currentMaterialsPayload();
  assert.deepEqual(Object.keys(panelPayload.custom_presets).sort(), ['AddedByA', 'EditedByA']);
  const fullSnap = NekoMaterials.snapshot();
  assert.deepEqual(
    Object.keys(fullSnap.custom_presets).sort(),
    ['AddedByA', 'DeletedByB', 'EditedByA', 'EditedByB'],
  );

  // Normal save readback clears dirty state when no edits happened during the save.
  const diskAfterSave = makeBaseMaterials(29, {
    EditedByB: makePresetSpecParams(12),
    EditedByA: makePresetSpecParams(29),
    AddedByA: makePresetSpecParams(26),
  });
  diskAfterSave.components = { input: { ...input } };
  NekoMaterials.sync({ enabled: true, materials: diskAfterSave }, { submitted: fullSnap });
  assert.equal(NekoMaterials.isDirty(), false);

  // Concurrent edit while save is in flight (keepEdits=true):
  // Panel A sets blur=32 and submits, then edits blur=35 before readback returns.
  clickTab('基础材质');
  const rangeSave = harness.findDescendants(pane, (n) => n.tagName === 'INPUT' && n.getAttribute('type') === 'range')[0];
  rangeSave.value = '32';
  rangeSave.dispatchEvent({ type: 'input' });
  const inflightSnap = NekoMaterials.snapshot();

  rangeSave.value = '35';
  rangeSave.dispatchEvent({ type: 'input' });
  clickTab('组件材质');
  const inputBlur = harness.findDescendants(pane, (n) => n.getAttribute('type') === 'range')[0];
  inputBlur.value = '25';
  inputBlur.dispatchEvent({ type: 'input' });

  // Meanwhile, Panel B deleted EditedByA on disk and added AddedByB.
  const concurrentDisk = makeBaseMaterials(32, {
    EditedByB: makePresetSpecParams(40),
    AddedByA: makePresetSpecParams(26),
    AddedByB: makePresetSpecParams(15),
  });
  concurrentDisk.enabled = false;
  concurrentDisk.quality = 'saver';
  concurrentDisk.lock = true;
  concurrentDisk.dark = { global: { blur: 45 } };
  concurrentDisk.components = { input: { ...input, opacity: 0.2 } };
  NekoMaterials.sync({ enabled: true, materials: concurrentDisk }, { submitted: inflightSnap });

  assert.equal(NekoMaterials.isDirty(), true);
  const afterKeepEdits = NekoMaterials.snapshot();
  assert.equal(afterKeepEdits.global.blur, 35);
  assert.equal(afterKeepEdits.enabled, false);
  assert.equal(afterKeepEdits.quality, 'saver');
  assert.equal(afterKeepEdits.lock, true);
  assert.equal(afterKeepEdits.dark.global.blur, 45);
  assert.deepEqual({ ...afterKeepEdits.components.input }, { mode: 'custom', blur: 25, opacity: 0.2 });
  assert.equal('EditedByA' in afterKeepEdits.custom_presets, false, 'concurrent delete must not remain in draft');
  assert.equal(afterKeepEdits.custom_presets.EditedByB.global.blur, 40);
  assert.equal(afterKeepEdits.custom_presets.AddedByB.global.blur, 15);
  const nextPayload = NekoMaterials.submitPayload();
  assert.deepEqual(Object.keys(nextPayload.custom_presets), []);
  assert.equal(nextPayload.enabled, false);
  assert.equal(nextPayload.quality, 'saver');
});

test('component preset choices and defaults follow the backend supported IDs', async () => {
  const initial = makeBaseMaterials(22, { Studio: makePresetSpecParams(35) });
  initial.preset = 'Studio';
  const presets = {
    clear: { params: makePresetSpecParams(14) },
    frosted: { params: makePresetSpecParams(18) },
    custom: { params: makePresetSpecParams(22) },
  };
  const harness = createStudioHarness(initial, {
    specExtra: {
      presets,
      component_preset_ids: ['clear', 'frosted'],
      components: [{ id: 'input', label: 'Input' }],
    },
  });
  await harness.bootMaterials();
  const { NekoMaterials } = harness.window;
  const nav = harness.document.getElementById('mt-tabs');
  nav.children.find((button) => button.textContent === '组件材质').click();
  const pane = harness.document.getElementById('mt-pane');
  const getSelects = () => harness.findDescendants(pane, (node) => node.tagName === 'SELECT');
  const [mode] = getSelects();
  mode.value = 'preset';
  mode.dispatchEvent({ type: 'change' });

  const select = getSelects()[1];
  assert.deepEqual(select.children.map((option) => option.getAttribute('value')), ['clear', 'frosted']);
  assert.equal(NekoMaterials.snapshot().components.input.preset, 'frosted');
  select.value = 'clear';
  select.dispatchEvent({ type: 'change' });
  assert.equal(NekoMaterials.submitPayload().components.input.preset, 'clear');
});

test('renderMeta tracks name and enabled drafts independently across palette readbacks', () => {
  const initial = makeBaseMaterials(22, {});
  const harness = createStudioHarness(initial);
  const { __ntsPanel } = harness.window;

  __ntsPanel.state.palette = { name: 'Old', enabled: false, updated_at: '2026-11-26T10:00:00Z' };
  __ntsPanel.renderMeta({ discard: true });
  assert.equal(harness.themeNameInput.value, 'Old');
  assert.equal(harness.themeEnabledInput.checked, false);
  assert.equal(__ntsPanel.metaDirtyCount(), 0);

  // User edits only the theme name while enabled remains false.
  harness.themeNameInput.value = 'RenamedDraft';
  assert.equal(__ntsPanel.metaDirtyCount(), 1);

  // Scheduled theme switch enables the newly selected theme on disk and triggers readback without discard.
  __ntsPanel.state.palette = { name: 'Scheduled', enabled: true, updated_at: '2026-11-26T12:00:00Z' };
  __ntsPanel.renderMeta();

  assert.equal(harness.themeNameInput.value, 'RenamedDraft');
  assert.equal(harness.themeEnabledInput.checked, true);
  assert.equal(__ntsPanel.state.metaName, 'Scheduled');
  assert.equal(__ntsPanel.state.metaEnabled, true);
  assert.equal(__ntsPanel.metaDirtyCount(), 1);

  // Reverse case: discard resets both, then user flips only enabled=false while disk renames the theme.
  __ntsPanel.renderMeta({ discard: true });
  assert.equal(harness.themeNameInput.value, 'Scheduled');
  assert.equal(harness.themeEnabledInput.checked, true);
  assert.equal(__ntsPanel.metaDirtyCount(), 0);

  harness.themeEnabledInput.checked = false;
  assert.equal(__ntsPanel.metaDirtyCount(), 1);

  __ntsPanel.state.palette = { name: 'Evening', enabled: true, updated_at: '2026-11-26T18:00:00Z' };
  __ntsPanel.renderMeta();

  assert.equal(harness.themeNameInput.value, 'Evening');
  assert.equal(harness.themeEnabledInput.checked, false);
  assert.equal(__ntsPanel.state.metaName, 'Evening');
  assert.equal(__ntsPanel.state.metaEnabled, true);
  assert.equal(__ntsPanel.metaDirtyCount(), 1);
});

function mountPanelDomStubs(harness) {
  for (const id of [
    'toast', 'btn-apply', 'status', 'notice', 'notice-text',
    'mode-light', 'mode-dark',
    'preview-mode', 'preview', 'pv-body', 'pv-topbar', 'pv-user',
    'pv-ai', 'pv-link', 'pv-chip', 'pv-input-area', 'pv-input', 'pv-send',
    'dump', 'dump-foot', 'empty-hint', 'audit-list', 'audit-summary',
    'health-state', 'changes-card', 'changes-list', 'changes-count',
    'btn-undo', 'btn-redo',
  ]) {
    const node = harness.createNode('div');
    node.id = id;
  }
}

test('applyTheme omits unchanged enabled flag and includes it only when toggled', async () => {
  const initial = makeBaseMaterials(22, {});
  const harness = createStudioHarness(initial);
  const { __ntsPanel } = harness.window;
  mountPanelDomStubs(harness);

  let diskPalette = {
    name: 'Old',
    enabled: true,
    vars: {},
    dark_vars: {},
    updated_at: '2026-11-28T10:00:00Z',
  };
  const applyCalls = [];
  harness.setFetchHandler(async (url, opts) => {
    const body = opts && opts.body ? JSON.parse(opts.body) : {};
    if (String(url).endsWith('/run/apply_theme')) {
      applyCalls.push(body);
      if (Object.prototype.hasOwnProperty.call(body, 'name')) diskPalette.name = body.name;
      if (Object.prototype.hasOwnProperty.call(body, 'enabled')) diskPalette.enabled = body.enabled;
      return { ok: true, status: 200, async json() { return { ok: true, result: { rejected: [] } }; } };
    }
    if (String(url).endsWith('/run/get_theme')) {
      return {
        ok: true,
        status: 200,
        async json() { return { ok: true, result: JSON.parse(JSON.stringify(diskPalette)) }; },
      };
    }
    return { ok: true, status: 200, async json() { return { ok: true, result: {} }; } };
  });

  __ntsPanel.state.palette = JSON.parse(JSON.stringify(diskPalette));
  __ntsPanel.renderMeta({ discard: true });

  // Simulate another panel disabling the theme on disk while Panel A has an unapplied name edit.
  diskPalette.enabled = false;
  harness.themeNameInput.value = 'RenamedByA';
  await __ntsPanel.applyTheme();

  assert.equal(applyCalls.length, 1);
  assert.equal(applyCalls[0].name, 'RenamedByA');
  assert.equal(Object.prototype.hasOwnProperty.call(applyCalls[0], 'enabled'), false);
  assert.equal(diskPalette.enabled, false, 'unrelated Apply must keep disk enabled=false');
  assert.equal(harness.themeEnabledInput.checked, false, 'readback refreshes untouched toggle');

  // When the user explicitly toggles enabled, applyTheme includes enabled in the payload.
  harness.themeEnabledInput.checked = true;
  await __ntsPanel.applyTheme();

  assert.equal(applyCalls.length, 2);
  assert.equal(Object.prototype.hasOwnProperty.call(applyCalls[1], 'enabled'), true);
  assert.equal(applyCalls[1].enabled, true);
  assert.equal(diskPalette.enabled, true);
});

async function checkQuickPresetDuringApply(rejectedKey) {
  const harness = createStudioHarness(makeBaseMaterials(22, {}));
  mountPanelDomStubs(harness);
  const panel = harness.window.__ntsPanel;
  const low = harness.createNode('button');
  const high = harness.createNode('button');
  low.id = 'btn-glow-low';
  high.id = 'btn-glow-high';
  harness.initQuickPresets();

  const keys = ['--nts-ambient-glow', '--nts-glass-dispersion', '--nts-glass-caustic', '--nts-panel-glow-pulse'];
  const lowVars = Object.fromEntries(keys.map((key) => [key, '0.15']));
  const highVars = Object.fromEntries(keys.map((key) => [key, '0.85']));
  const disk = { name: 'Saved', enabled: true, vars: { ...lowVars }, dark_vars: {} };
  panel.state.palette = structuredClone(disk);
  panel.renderMeta({ discard: true });

  let finishWrite;
  const firstWrite = new Promise((resolve) => { finishWrite = resolve; });
  const submissions = [];
  harness.setFetchHandler(async (url, opts) => {
    let result = {};
    if (String(url).endsWith('/run/apply_theme')) {
      const { vars } = JSON.parse(opts.body);
      submissions.push(vars);
      const accepted = { ...vars };
      const rejected = [];
      if (submissions.length === 1) {
        await firstWrite;
        if (rejectedKey) {
          delete accepted[rejectedKey];
          rejected.push('Rejected ' + rejectedKey);
        }
      }
      Object.assign(disk.vars, accepted);
      result = { rejected };
    } else if (String(url).endsWith('/run/get_theme')) {
      result = structuredClone(disk);
    }
    return { ok: true, status: 200, async json() { return { ok: true, result }; } };
  });

  high.click();
  const applying = panel.applyTheme();
  try {
    assert.deepEqual(submissions, [highVars]);
    assert.equal(panel.state.busy, true);
    low.click();
  } finally {
    finishWrite();
  }
  await applying;

  const savedAfterFirstWrite = { ...highVars };
  const pendingAfterFirstWrite = { ...lowVars };
  if (rejectedKey) {
    savedAfterFirstWrite[rejectedKey] = lowVars[rejectedKey];
    delete pendingAfterFirstWrite[rejectedKey];
  }
  assert.deepEqual(disk.vars, savedAfterFirstWrite);
  assert.deepEqual({ ...panel.state.edited.light }, pendingAfterFirstWrite);
  await panel.applyTheme();
  assert.deepEqual(submissions, [highVars, pendingAfterFirstWrite]);
  assert.deepEqual(disk.vars, lowVars);
  assert.deepEqual(Object.keys(panel.state.edited.light), []);
}

test('Apply keeps a quick preset changed back to its original value while the write is pending', async () => {
  await checkQuickPresetDuringApply(null);
});

test('a superseded rejection does not restore the submitted value over a newer quick preset', async () => {
  await checkQuickPresetDuringApply('--nts-glass-caustic');
});

test('Apply adopts another panel’s material settings and resubmits only the newer local blur as a draft', async () => {
  const initial = makeBaseMaterials(22, {});
  const harness = createStudioHarness(initial);
  mountPanelDomStubs(harness);
  await harness.bootMaterials();
  const { NekoMaterials, __ntsPanel: panel } = harness.window;
  const disk = { name: 'Saved', enabled: true, vars: {}, dark_vars: {}, materials: initial };
  panel.state.palette = structuredClone(disk);
  panel.renderMeta({ discard: true });
  NekoMaterials.sync(disk);

  const tabs = harness.document.getElementById('mt-tabs');
  tabs.children.find((node) => node.textContent === '基础材质').click();
  const pane = harness.document.getElementById('mt-pane');
  const blur = harness.findDescendants(pane, (node) => node.getAttribute('type') === 'range')[0];
  let finishFirstWrite;
  const firstWrite = new Promise((resolve) => { finishFirstWrite = resolve; });
  const submissions = [];
  harness.setFetchHandler(async (url, options) => {
    let result = {};
    if (String(url).endsWith('/run/apply_theme')) {
      const payload = JSON.parse(options.body);
      submissions.push(payload);
      if (submissions.length === 1) await firstWrite;
      Object.assign(disk.vars, payload.vars);
      if (payload.materials) disk.materials = structuredClone(payload.materials);
      result = { rejected: [] };
    } else if (String(url).endsWith('/run/get_theme')) {
      result = structuredClone(disk);
    }
    return { ok: true, status: 200, async json() { return { ok: true, result }; } };
  });

  panel.markEdited('--nts-accent', '#123456');
  const applying = panel.applyTheme();
  try {
    assert.deepEqual(submissions[0].vars, { '--nts-accent': '#123456' });
    assert.equal(submissions[0].materials, undefined);
    blur.value = '37';
    blur.dispatchEvent({ type: 'input' });
    disk.materials = { ...makeBaseMaterials(25, {}), enabled: false, quality: 'saver' };
  } finally {
    finishFirstWrite();
  }
  await applying;
  assert.equal(NekoMaterials.isDirty(), true);
  await panel.applyTheme();
  assert.equal(submissions[1].materials.global.blur, 37);
  assert.equal(submissions[1].materials.enabled, false);
  assert.equal(submissions[1].materials.quality, 'saver');
  assert.equal(NekoMaterials.isDirty(), false);
});

test('preset delete, rename, and duplicate callbacks reconcile untouched custom_presets against server baseline', async () => {
  async function setupPresetScenario(entryHandler, promptAnswer) {
    const basePresets = {
      P: makePresetSpecParams(10),
      R: makePresetSpecParams(12),
      Q: makePresetSpecParams(14),
    };
    const initial = makeBaseMaterials(18, basePresets);
    const harness = createStudioHarness(initial, {
      entryHandler,
      showPrompt: promptAnswer ? () => promptAnswer : null,
    });
    await harness.bootMaterials();
    const { NekoMaterials } = harness.window;
    NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

    const nav = harness.document.getElementById('mt-tabs');
    const presetsTab = nav.children.find((b) => b.textContent === '预设与画质');
    assert.ok(presetsTab);
    presetsTab.click();

    const findPresetAction = (presetName, actionLabel) => {
      const pane = harness.document.getElementById('mt-pane');
      const wraps = harness.findDescendants(pane, (n) => n.classList.contains('mt-preset-wrap'));
      const targetWrap = wraps.find((w) => {
        const b = harness.findDescendants(w, (n) => n.tagName === 'B')[0];
        return b && b.textContent === presetName;
      });
      assert.ok(targetWrap, `missing preset card wrapper for ${presetName}`);
      const btn = harness.findDescendants(
        targetWrap,
        (n) => n.tagName === 'BUTTON' && n.textContent === actionLabel,
      )[0];
      assert.ok(btn, `missing ${actionLabel} button for ${presetName}`);
      return btn;
    };

    return { harness, NekoMaterials, findPresetAction };
  }

  // 1. Delete Q while another panel updated P to blur=30 and deleted R.
  {
    const { NekoMaterials, findPresetAction } = await setupPresetScenario((entryId, args) => {
      if (entryId === 'delete_material_preset') {
        assert.equal(args.name, 'Q');
        return {
          materials: makeBaseMaterials(18, { P: makePresetSpecParams(30) }),
        };
      }
    });
    findPresetAction('Q', '删除').click();
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(NekoMaterials.isDirty(), false);
    assert.deepEqual(Object.keys(NekoMaterials.submitPayload().custom_presets), []);
    const snap = NekoMaterials.snapshot();
    assert.deepEqual(Object.keys(snap.custom_presets), ['P']);
    assert.equal(snap.custom_presets.P.global.blur, 30);
  }

  // 2. Rename Q -> Q2 while another panel updated P=30 and deleted R.
  {
    const { NekoMaterials, findPresetAction } = await setupPresetScenario((entryId, args) => {
      if (entryId === 'rename_material_preset') {
        assert.equal(args.name, 'Q');
        assert.equal(args.new_name, 'Q2');
        return {
          name: 'Q2',
          materials: makeBaseMaterials(18, {
            P: makePresetSpecParams(30),
            Q2: makePresetSpecParams(14),
          }),
        };
      }
    }, 'Q2');
    findPresetAction('Q', '改名').click();
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(NekoMaterials.isDirty(), false);
    assert.deepEqual(Object.keys(NekoMaterials.submitPayload().custom_presets), []);
    const snap = NekoMaterials.snapshot();
    assert.deepEqual(Object.keys(snap.custom_presets).sort(), ['P', 'Q2']);
    assert.equal(snap.custom_presets.P.global.blur, 30);
  }

  // 3. Duplicate Q -> Q Copy while another panel updated P=30 and deleted R.
  {
    const { NekoMaterials, findPresetAction } = await setupPresetScenario((entryId, args) => {
      if (entryId === 'duplicate_material_preset') {
        assert.equal(args.name, 'Q');
        assert.equal(args.new_name, 'Q Copy');
        return {
          name: 'Q Copy',
          materials: makeBaseMaterials(18, {
            P: makePresetSpecParams(30),
            Q: makePresetSpecParams(14),
            'Q Copy': makePresetSpecParams(14),
          }),
        };
      }
    }, 'Q Copy');
    findPresetAction('Q', '复制').click();
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(NekoMaterials.isDirty(), false);
    assert.deepEqual(Object.keys(NekoMaterials.submitPayload().custom_presets), []);
    const snap = NekoMaterials.snapshot();
    assert.deepEqual(Object.keys(snap.custom_presets).sort(), ['P', 'Q', 'Q Copy']);
    assert.equal(snap.custom_presets.P.global.blur, 30);
  }
});

test('renderMeta clears submitted empty name to default and refreshes untouched focused name input', () => {
  const initial = makeBaseMaterials(22, {});
  const harness = createStudioHarness(initial);
  const { __ntsPanel } = harness.window;

  __ntsPanel.state.palette = { name: 'CustomName', enabled: true, updated_at: '2026-11-28T10:00:00Z' };
  __ntsPanel.renderMeta({ discard: true });
  assert.equal(harness.themeNameInput.value, 'CustomName');

  // Clearing #theme-name and applying nameSubmitted='' restores server default name cleanly.
  harness.themeNameInput.value = '';
  __ntsPanel.state.palette = { name: '默认主题', enabled: true, updated_at: '2026-11-28T10:01:00Z' };
  __ntsPanel.renderMeta({ nameSubmitted: '' });
  assert.equal(harness.themeNameInput.value, '默认主题');
  assert.equal(__ntsPanel.state.metaName, '默认主题');
  assert.equal(__ntsPanel.metaDirtyCount(), 0);

  // When focus rests on an untouched #theme-name input, external rename still refreshes the input.
  harness.document.activeElement = harness.themeNameInput;
  __ntsPanel.state.palette = { name: 'ExternalName', enabled: true, updated_at: '2026-11-28T10:02:00Z' };
  __ntsPanel.renderMeta();
  assert.equal(harness.themeNameInput.value, 'ExternalName');
  assert.equal(__ntsPanel.metaDirtyCount(), 0);

  // While server name has not changed, trailing whitespace typed mid-edit is preserved.
  harness.themeNameInput.value = 'ExternalName ';
  __ntsPanel.state.palette = { name: 'ExternalName', enabled: true, updated_at: '2026-11-28T10:02:30Z' };
  __ntsPanel.renderMeta();
  assert.equal(harness.themeNameInput.value, 'ExternalName ');
  assert.equal(__ntsPanel.metaDirtyCount(), 0);

  // If another panel renames the theme while focus sits on a whitespace-only variation, refresh cleanly.
  __ntsPanel.state.palette = { name: 'AnotherExternal', enabled: true, updated_at: '2026-11-28T10:03:00Z' };
  __ntsPanel.renderMeta();
  assert.equal(harness.themeNameInput.value, 'AnotherExternal');
  assert.equal(__ntsPanel.metaDirtyCount(), 0);

  // Real non-whitespace edits stay intact even if another panel renames the theme while focused.
  harness.themeNameInput.value = 'AnotherExternal Draft';
  __ntsPanel.state.palette = { name: 'YetAnother', enabled: true, updated_at: '2026-11-28T10:04:00Z' };
  __ntsPanel.renderMeta();
  assert.equal(harness.themeNameInput.value, 'AnotherExternal Draft');
});

test('reconcileUntouchedPresets canonicalizes key order to prevent false dirty state', async () => {
  const initial = makeBaseMaterials(18, { A: makePresetSpecParams(10) });
  const harness = createStudioHarness(initial, {
    showPrompt: () => 'A Copy',
    entryHandler(entryId, args) {
      if (entryId === 'duplicate_material_preset') {
        assert.equal(args.name, 'A');
        assert.equal(args.new_name, 'A Copy');
        // Another panel added B before A Copy was appended on the server.
        return {
          name: 'A Copy',
          materials: makeBaseMaterials(18, {
            A: makePresetSpecParams(10),
            B: makePresetSpecParams(20),
            'A Copy': makePresetSpecParams(10),
          }),
        };
      }
    },
  });
  await harness.bootMaterials();
  const { NekoMaterials } = harness.window;
  NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

  const nav = harness.document.getElementById('mt-tabs');
  nav.children.find((b) => b.textContent === '预设与画质').click();
  const pane = harness.document.getElementById('mt-pane');
  const dupBtn = harness.findDescendants(
    pane,
    (n) => n.tagName === 'BUTTON' && n.textContent === '复制',
  )[0];
  assert.ok(dupBtn);
  dupBtn.click();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(NekoMaterials.isDirty(), false);
  assert.deepEqual(Object.keys(NekoMaterials.submitPayload().custom_presets), []);
  assert.deepEqual(Object.keys(NekoMaterials.snapshot().custom_presets), ['A', 'B', 'A Copy']);
});

test('applyTheme waits for in-flight preset op and stale preset response respects BASELINE_GEN', async () => {
  // Case A: applyTheme waits for in-flight delete_material_preset before reading materials payload.
  {
    let resolveDelete;
    const deleteDeferred = new Promise((resolve) => { resolveDelete = resolve; });
    const initial = makeBaseMaterials(18, {
      P: makePresetSpecParams(10),
      Q: makePresetSpecParams(14),
    });
    const harness = createStudioHarness(initial, {
      entryHandler(entryId) {
        if (entryId === 'delete_material_preset') return deleteDeferred;
      },
    });
    mountPanelDomStubs(harness);
    await harness.bootMaterials();
    const { NekoMaterials, __ntsPanel } = harness.window;

    let diskPalette = {
      name: 'Default',
      enabled: true,
      vars: {},
      dark_vars: {},
      materials: JSON.parse(JSON.stringify(initial)),
      updated_at: '2026-11-28T10:00:00Z',
    };
    const applyCalls = [];
    harness.setFetchHandler(async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : {};
      if (String(url).endsWith('/run/apply_theme')) {
        applyCalls.push(body);
        if (body.vars) Object.assign(diskPalette.vars, body.vars);
        return { ok: true, status: 200, async json() { return { ok: true, result: { rejected: [] } }; } };
      }
      if (String(url).endsWith('/run/get_theme')) {
        return {
          ok: true,
          status: 200,
          async json() { return { ok: true, result: JSON.parse(JSON.stringify(diskPalette)) }; },
        };
      }
      return { ok: true, status: 200, async json() { return { ok: true, result: {} }; } };
    });

    __ntsPanel.state.palette = JSON.parse(JSON.stringify(diskPalette));
    __ntsPanel.renderMeta({ discard: true });
    NekoMaterials.sync(diskPalette);

    const nav = harness.document.getElementById('mt-tabs');
    nav.children.find((b) => b.textContent === '预设与画质').click();
    const pane = harness.document.getElementById('mt-pane');
    const qWrap = harness.findDescendants(pane, (n) => n.classList.contains('mt-preset-wrap')).find((w) => {
      const b = harness.findDescendants(w, (n) => n.tagName === 'B')[0];
      return b && b.textContent === 'Q';
    });
    assert.ok(qWrap);
    const delBtn = harness.findDescendants(qWrap, (n) => n.tagName === 'BUTTON' && n.textContent === '删除')[0];
    delBtn.click();
    assert.equal(NekoMaterials.isPresetOpPending(), true);

    __ntsPanel.state.edited.light['--nts-accent'] = '#123456';
    const applyPromise = __ntsPanel.applyTheme();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(applyCalls.length, 0, 'applyTheme must wait while delete_material_preset is in flight');

    diskPalette.materials = makeBaseMaterials(18, { P: makePresetSpecParams(10) });
    resolveDelete({ materials: JSON.parse(JSON.stringify(diskPalette.materials)) });
    await applyPromise;

    assert.equal(applyCalls.length, 1);
    assert.equal(applyCalls[0].vars['--nts-accent'], '#123456');
    assert.equal(Object.prototype.hasOwnProperty.call(applyCalls[0], 'materials'), false);
    assert.equal(NekoMaterials.isDirty(), false);
  }

  // Case B: intervening sync() advances BASELINE_GEN so a stale delete response does not erase newly synced preset Y.
  {
    let resolveDelete;
    const deleteDeferred = new Promise((resolve) => { resolveDelete = resolve; });
    const initial = makeBaseMaterials(18, {
      P: makePresetSpecParams(10),
      Q: makePresetSpecParams(14),
    });
    const harness = createStudioHarness(initial, {
      entryHandler(entryId) {
        if (entryId === 'delete_material_preset') return deleteDeferred;
      },
    });
    await harness.bootMaterials();
    const { NekoMaterials } = harness.window;
    NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

    const nav = harness.document.getElementById('mt-tabs');
    nav.children.find((b) => b.textContent === '预设与画质').click();
    const pane = harness.document.getElementById('mt-pane');
    const qWrap = harness.findDescendants(pane, (n) => n.classList.contains('mt-preset-wrap')).find((w) => {
      const b = harness.findDescendants(w, (n) => n.tagName === 'B')[0];
      return b && b.textContent === 'Q';
    });
    const delBtn = harness.findDescendants(qWrap, (n) => n.tagName === 'BUTTON' && n.textContent === '删除')[0];
    delBtn.click();

    // Intervening readback arrives before the delete response and introduces preset Y.
    NekoMaterials.sync({
      enabled: true,
      materials: makeBaseMaterials(18, {
        P: makePresetSpecParams(10),
        Y: makePresetSpecParams(24),
      }),
    });

    // Stale delete response lacks Y; targeted delta keeps Y intact.
    resolveDelete({
      materials: makeBaseMaterials(18, { P: makePresetSpecParams(10) }),
    });
    await new Promise((resolve) => setImmediate(resolve));

    const snap = NekoMaterials.snapshot();
    assert.equal('Y' in snap.custom_presets, true);
    assert.equal('Q' in snap.custom_presets, false);
    assert.equal(NekoMaterials.isDirty(), false);
  }
});

test('auditRowsForMode models bubble glass tint, gradients, and text-gradient contrast without darkNative leaks', () => {
  const initial = makeBaseMaterials(22, {});
  const harness = createStudioHarness(initial);
  mountPanelDomStubs(harness);
  const { __ntsPanel } = harness.window;

  // 1. Opaque white --nts-bubble-glass-tint overrides black user bubble background; applyAuditFix picks dark text.
  __ntsPanel.state.palette = {
    name: 'GlassTest',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#101010',
      '--nts-user-bubble-bg': '#000000',
      '--nts-user-bubble-text': '#ffffff',
      '--nts-bubble-glass-tint': '#ffffff',
    },
    dark_vars: {},
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  __ntsPanel.state.cleared = { light: {}, dark: {} };
  __ntsPanel.state.mode = 'light';

  let lightRows = __ntsPanel.auditRowsForMode('light');
  const userRow = lightRows.find((r) => r.key === '--nts-user-bubble-text');
  assert.ok(userRow);
  assert.equal(userRow.ok, false);
  assert.equal(userRow.ratio, 1);
  assert.equal(userRow.canAutoFix, true);
  assert.equal(__ntsPanel.applyAuditFix(userRow, true), true);
  lightRows = __ntsPanel.auditRowsForMode('light');
  const fixedUserRow = lightRows.find((r) => r.key === '--nts-user-bubble-text');
  assert.ok(fixedUserRow && fixedUserRow.ok);

  // 2. Dark AI bubble gradient over white AI bubble background fails dark AI text.
  __ntsPanel.state.palette = {
    name: 'GradTest',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#ffffff',
      '--nts-ai-bubble-bg': '#ffffff',
      '--nts-ai-bubble-gradient': 'linear-gradient(135deg, #111111 0%, #222222 100%)',
      '--nts-ai-bubble-text': '#111111',
    },
    dark_vars: {},
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  lightRows = __ntsPanel.auditRowsForMode('light');
  const aiRow = lightRows.find((r) => r.key === '--nts-ai-bubble-text');
  assert.ok(aiRow);
  assert.equal(aiRow.ok, false);

  // 3. Unreadable --nts-text-gradient stop flags the row as non-autofixable and refuses overwrite.
  __ntsPanel.state.palette = {
    name: 'TextGradTest',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#000000',
      '--nts-user-bubble-bg': '#000000',
      '--nts-user-bubble-text': '#ffffff',
      '--nts-text-gradient': 'linear-gradient(120deg, #ffffff 0%, #111111 100%)',
    },
    dark_vars: {},
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  lightRows = __ntsPanel.auditRowsForMode('light');
  const textGradRow = lightRows.find((r) => r.key === '--nts-text-gradient');
  assert.ok(textGradRow);
  assert.equal(textGradRow.ok, false);
  assert.equal(textGradRow.canAutoFix, false);
  assert.equal(__ntsPanel.applyAuditFix(textGradRow, true), false);
  assert.equal(
    Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-text-gradient'),
    false,
  );

  // 4. Dark mode without explicit --nts-bubble-glass-tint ignores CATALOG darkNative example tint.
  __ntsPanel.state.palette = {
    name: 'DarkNoTint',
    enabled: true,
    vars: {},
    dark_vars: {
      '--nts-chat-bg': '#000000',
      '--nts-user-bubble-bg': '#000000',
      '--nts-user-bubble-text': '#ffffff',
    },
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  const darkRows = __ntsPanel.auditRowsForMode('dark');
  const darkUserRow = darkRows.find((r) => r.key === '--nts-user-bubble-text');
  assert.ok(darkUserRow);
  assert.equal(darkUserRow.ok, true);
  assert.equal(darkUserRow.ratio, 21);
});

test('preset-operation readback reconciles untouched active material state while preserving local drafts', async () => {
  // 1. Codex reproduction: clean Panel A deletes Q after Panel B changed preset/params -> stays clean.
  {
    const initial = makeBaseMaterials(18, { Q: makePresetSpecParams(14) });
    initial.preset = 'clear';
    const remoteState = makeBaseMaterials(37, {});
    remoteState.preset = 'custom';
    remoteState.quality = 'high';
    remoteState.dark = { global: { blur: 28 } };
    remoteState.components = { topbar: { mode: 'preset', preset: 'clear' } };

    const harness = createStudioHarness(initial, {
      entryHandler(entryId, args) {
        if (entryId === 'delete_material_preset') {
          assert.equal(args.name, 'Q');
          return { materials: JSON.parse(JSON.stringify(remoteState)) };
        }
      },
    });
    await harness.bootMaterials();
    const { NekoMaterials, __ntsPanel } = harness.window;
    NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

    const nav = harness.document.getElementById('mt-tabs');
    nav.children.find((b) => b.textContent === '预设与画质').click();
    const pane = harness.document.getElementById('mt-pane');
    const delBtn = harness.findDescendants(
      pane,
      (n) => n.tagName === 'BUTTON' && n.textContent === '删除',
    )[0];
    assert.ok(delBtn);
    delBtn.click();
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(NekoMaterials.isDirty(), false);
    assert.equal(__ntsPanel.currentMaterialsPayload(), null);
    const snap = NekoMaterials.snapshot();
    assert.equal(snap.preset, 'custom');
    assert.equal(snap.global.blur, 37);
    assert.equal(snap.quality, 'high');
    assert.equal(snap.dark.global.blur, 28);
    assert.equal(snap.components.topbar.preset, 'clear');
    assert.equal('Q' in snap.custom_presets, false);
  }

  // 2. Dirty Panel A edits blur=25 locally, then renames Q -> Q2 while Panel B changed preset/blur/quality.
  {
    const initial = makeBaseMaterials(18, { Q: makePresetSpecParams(14) });
    initial.preset = 'clear';
    const remoteState = makeBaseMaterials(37, { Q2: makePresetSpecParams(14) });
    remoteState.preset = 'custom';
    remoteState.quality = 'high';

    const harness = createStudioHarness(initial, {
      showPrompt: () => 'Q2',
      entryHandler(entryId, args) {
        if (entryId === 'rename_material_preset') {
          assert.equal(args.name, 'Q');
          assert.equal(args.new_name, 'Q2');
          return { name: 'Q2', materials: JSON.parse(JSON.stringify(remoteState)) };
        }
      },
    });
    await harness.bootMaterials();
    const { NekoMaterials } = harness.window;
    NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

    const nav = harness.document.getElementById('mt-tabs');
    nav.children.find((b) => b.textContent === '基础材质').click();
    const pane = harness.document.getElementById('mt-pane');
    const rangeInput = harness.findDescendants(
      pane,
      (n) => n.tagName === 'INPUT' && n.getAttribute('type') === 'range',
    )[0];
    rangeInput.value = '25';
    rangeInput.dispatchEvent({ type: 'input' });

    nav.children.find((b) => b.textContent === '预设与画质').click();
    const renameBtn = harness.findDescendants(
      pane,
      (n) => n.tagName === 'BUTTON' && n.textContent === '改名',
    )[0];
    assert.ok(renameBtn);
    renameBtn.click();
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(NekoMaterials.isDirty(), true);
    const snap = NekoMaterials.snapshot();
    assert.equal(snap.global.blur, 25);
    assert.equal(snap.preset, 'custom');
    assert.equal(snap.quality, 'high');
    assert.deepEqual(Object.keys(NekoMaterials.submitPayload().custom_presets), []);
  }

  // 3. Panel A deletes currently selected preset Q after Panel B already switched disk preset to 'clear'.
  {
    const initial = makeBaseMaterials(14, { Q: makePresetSpecParams(14) });
    initial.preset = 'Q';
    const remoteState = makeBaseMaterials(20, {});
    remoteState.preset = 'clear';

    const harness = createStudioHarness(initial, {
      entryHandler(entryId, args) {
        if (entryId === 'delete_material_preset') {
          assert.equal(args.name, 'Q');
          return { materials: JSON.parse(JSON.stringify(remoteState)) };
        }
      },
    });
    await harness.bootMaterials();
    const { NekoMaterials } = harness.window;
    NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

    const nav = harness.document.getElementById('mt-tabs');
    nav.children.find((b) => b.textContent === '预设与画质').click();
    const pane = harness.document.getElementById('mt-pane');
    const delBtn = harness.findDescendants(
      pane,
      (n) => n.tagName === 'BUTTON' && n.textContent === '删除',
    )[0];
    assert.ok(delBtn);
    delBtn.click();
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(NekoMaterials.isDirty(), false);
    const snap = NekoMaterials.snapshot();
    assert.equal(snap.preset, 'clear');
    assert.equal(snap.global.blur, 20);
  }
});

test('contrastFixColor picks the closer light direction and audit handles active text-gradient cleanly', () => {
  const initial = makeBaseMaterials(22, {});
  const harness = createStudioHarness(initial);
  mountPanelDomStubs(harness);
  const { __ntsPanel } = harness.window;

  // 1. Light gray text on medium gray (initial ratio ~2.86 < 3.05): moving toward white passes in far fewer steps than black.
  const lightFix = __ntsPanel.contrastFixColor(
    { r: 205, g: 205, b: 205, a: 1 },
    { r: 118, g: 118, b: 118, a: 1 },
    3.05,
  );
  assert.ok(lightFix);
  assert.equal(lightFix.toward, 'light');
  assert.equal(lightFix.t < 0.5, true);
  assert.equal(lightFix.ratio >= 3.05, true);

  // Dark gray text on medium gray (initial ratio ~2.51 < 3.05) still moves toward black.
  const darkFix = __ntsPanel.contrastFixColor(
    { r: 58, g: 58, b: 58, a: 1 },
    { r: 118, g: 118, b: 118, a: 1 },
    3.05,
  );
  assert.ok(darkFix);
  assert.equal(darkFix.toward, 'dark');
  assert.equal(darkFix.t < 0.5, true);

  // 2. Passing --nts-text-gradient supersedes a failing solid bubble text color (no false red / unused solid edit).
  __ntsPanel.state.palette = {
    name: 'PassingTextGrad',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#000000',
      '--nts-user-bubble-bg': '#000000',
      '--nts-user-bubble-text': '#111111',
      '--nts-text-gradient': 'linear-gradient(120deg, #ffffff 0%, #e0e0e0 100%)',
    },
    dark_vars: {},
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  __ntsPanel.state.cleared = { light: {}, dark: {} };
  __ntsPanel.state.mode = 'light';

  const passingRows = __ntsPanel.auditRowsForMode('light');
  const passingUserRow = passingRows.find((r) => r.key === '--nts-text-gradient' && r.name === '用户气泡文字');
  assert.ok(passingUserRow);
  assert.equal(passingUserRow.ok, true);
  assert.equal(passingUserRow.canAutoFix, false);

  const passingDarkVars = {
    '--nts-chat-bg': '#101010',
    '--nts-topbar-bg': '#101010',
    '--nts-topbar-text': '#ffffff',
    '--nts-input-bg': '#101010',
    '--nts-input-text': '#ffffff',
    '--nts-input-placeholder': '#c0c0c0',
    '--nts-panel-text': '#ffffff',
    '--nts-panel-text-sub': '#c0c0c0',
    '--nts-ai-bubble-bg': '#101010',
    '--nts-ai-bubble-text': '#ffffff',
    '--nts-user-bubble-bg': '#101010',
    '--nts-user-bubble-text': '#ffffff',
    '--nts-send-bg': '#101010',
    '--nts-send-text': '#ffffff',
    '--nts-chip-bg': '#101010',
    '--nts-chip-text': '#ffffff',
    '--nts-link': '#8ec8ff',
  };

  // 3. When only --nts-text-gradient rows fail, fixAllAudit directs the user to adjust the gradient.
  __ntsPanel.state.palette = {
    name: 'OnlyGradFail',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#000000',
      '--nts-user-bubble-bg': '#000000',
      '--nts-user-bubble-text': '#ffffff',
      '--nts-text-gradient': 'linear-gradient(120deg, #ffffff 0%, #111111 100%)',
    },
    dark_vars: passingDarkVars,
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  __ntsPanel.fixAllAudit();
  const toastNode = harness.document.getElementById('toast');
  assert.match(toastNode.textContent, /--nts-text-gradient/);

  // 4. When solid rows are fixed alongside failing gradient rows, toast deduplicates gradient count per (mode, key).
  __ntsPanel.state.palette = {
    name: 'MixedFixAndGrad',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#000000',
      '--nts-topbar-bg': '#ffffff',
      '--nts-topbar-text': '#eeeeee',
      '--nts-user-bubble-bg': '#000000',
      '--nts-user-bubble-text': '#ffffff',
      '--nts-text-gradient': 'linear-gradient(120deg, #ffffff 0%, #111111 100%)',
    },
    dark_vars: passingDarkVars,
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  __ntsPanel.fixAllAudit();
  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-topbar-text'), true);
  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-text-gradient'), false);
  assert.match(toastNode.textContent, /1 项自动调不动/);

  // 5. Chip solid --nts-chip-text stays audited and auto-fixable even when --nts-text-gradient passes,
  //    and chip text-gradient is audited separately on its own row.
  __ntsPanel.state.palette = {
    name: 'ChipSolidAndGrad',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#ffffff',
      '--nts-chip-bg': '#ffffff',
      '--nts-chip-text': '#eeeeee',
      '--nts-text-gradient': 'linear-gradient(120deg, #111111 0%, #222222 100%)',
    },
    dark_vars: passingDarkVars,
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  const chipRows = __ntsPanel.auditRowsForMode('light');
  const solidChipRow = chipRows.find((r) => r.key === '--nts-chip-text');
  const gradChipRow = chipRows.find((r) => r.key === '--nts-text-gradient' && r.name.includes('chip'));
  assert.ok(solidChipRow, 'expected solid --nts-chip-text row');
  assert.equal(solidChipRow.ok, false);
  assert.equal(solidChipRow.canAutoFix, true);
  assert.ok(gradChipRow, 'expected separate chip gradient row');
  assert.equal(gradChipRow.ok, true);
  assert.equal(gradChipRow.canAutoFix, false);
  __ntsPanel.fixAllAudit();
  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-chip-text'), true);
  const fixedChipRow = __ntsPanel.auditRowsForMode('light').find((r) => r.key === '--nts-chip-text');
  assert.ok(fixedChipRow && fixedChipRow.ok);

  // Reverse: solid --nts-chip-text passes while --nts-text-gradient fails on chip.
  __ntsPanel.state.palette = {
    name: 'ChipGradFailOnly',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#ffffff',
      '--nts-chip-bg': '#ffffff',
      '--nts-chip-text': '#111111',
      '--nts-text-gradient': 'linear-gradient(120deg, #111111 0%, #eeeeee 100%)',
    },
    dark_vars: passingDarkVars,
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  const chipRevRows = __ntsPanel.auditRowsForMode('light');
  assert.equal(chipRevRows.find((r) => r.key === '--nts-chip-text').ok, true);
  const chipRevGrad = chipRevRows.find((r) => r.key === '--nts-text-gradient' && r.name.includes('chip'));
  assert.ok(chipRevGrad);
  assert.equal(chipRevGrad.ok, false);
  assert.equal(chipRevGrad.canAutoFix, false);

  // 6. fixAllAudit solves multi-surface variables (--nts-panel-text on chat + panel glass) jointly.
  __ntsPanel.state.palette = {
    name: 'DualSurfacePanelText',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#d8d8d8',
      '--nts-panel-glass-tint': '#9a9a9a',
      '--nts-panel-text': '#888888',
    },
    dark_vars: passingDarkVars,
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  __ntsPanel.fixAllAudit();
  const afterDual = __ntsPanel.auditRowsForMode('light').filter((r) => r.key === '--nts-panel-text');
  assert.equal(afterDual.length, 2);
  assert.equal(afterDual.every((r) => r.ok), true);

  // 6b. Narrow feasible window (#808080 over #000000 and #ffffff): 1/255 stepping finds #757575 (4.56:1 and 4.61:1).
  __ntsPanel.state.palette = {
    name: 'NarrowDualSurfaceWindow',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#000000',
      '--nts-panel-glass-tint': '#ffffff',
      '--nts-panel-text': '#808080',
    },
    dark_vars: passingDarkVars,
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  __ntsPanel.fixAllAudit();
  assert.equal(__ntsPanel.state.edited.light['--nts-panel-text'], '#757575');
  const afterNarrowDual = __ntsPanel.auditRowsForMode('light').filter((r) => r.key === '--nts-panel-text');
  assert.equal(afterNarrowDual.length, 2);
  assert.equal(afterNarrowDual.every((r) => r.ok), true);

  // 7. When nothing can be auto-fixed (#101010 vs #f0f0f0 has max joint contrast ~4.09 < 4.55)
  //    and a failing gradient also exists, toast mentions both.
  __ntsPanel.state.palette = {
    name: 'StuckSolidAndGrad',
    enabled: true,
    vars: {
      '--nts-chat-bg': '#101010',
      '--nts-panel-glass-tint': '#f0f0f0',
      '--nts-panel-text': '#808080',
      '--nts-user-bubble-bg': '#000000',
      '--nts-user-bubble-text': '#ffffff',
      '--nts-text-gradient': 'linear-gradient(120deg, #ffffff 0%, #111111 100%)',
    },
    dark_vars: passingDarkVars,
  };
  __ntsPanel.state.edited = { light: {}, dark: {} };
  __ntsPanel.fixAllAudit();
  assert.match(toastNode.textContent, /手动改背景色/);
  assert.match(toastNode.textContent, /--nts-text-gradient/);
});

test('applyTargetedBaselinePresetDelta reconciles stale pre-delete and pre-rename sync() without resurrecting presets', async () => {
  // 1. Stale pre-delete sync() arrives while delete_material_preset(Q) is in flight.
  {
    let resolveDelete;
    const deleteDeferred = new Promise((resolve) => { resolveDelete = resolve; });
    const initial = makeBaseMaterials(18, {
      P: makePresetSpecParams(10),
      Q: makePresetSpecParams(14),
    });
    initial.preset = 'Q';
    const harness = createStudioHarness(initial, {
      entryHandler(entryId) {
        if (entryId === 'delete_material_preset') return deleteDeferred;
      },
    });
    await harness.bootMaterials();
    const { NekoMaterials } = harness.window;
    NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

    const nav = harness.document.getElementById('mt-tabs');
    nav.children.find((b) => b.textContent === '预设与画质').click();
    const pane = harness.document.getElementById('mt-pane');
    const qWrap = harness.findDescendants(pane, (n) => n.classList.contains('mt-preset-wrap')).find((w) => {
      const b = harness.findDescendants(w, (n) => n.tagName === 'B')[0];
      return b && b.textContent === 'Q';
    });
    const delBtn = harness.findDescendants(qWrap, (n) => n.tagName === 'BUTTON' && n.textContent === '删除')[0];
    delBtn.click();

    // Intervening stale sync() read pre-delete disk state {P, Q}, bumping BASELINE_GEN and restoring Q in CURRENT.
    NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

    // Delete response finishes: targeted delta must drop Q from both BASELINE and CURRENT.
    const postDelete = makeBaseMaterials(18, { P: makePresetSpecParams(10) });
    postDelete.preset = 'custom';
    resolveDelete({ materials: postDelete });
    await new Promise((resolve) => setImmediate(resolve));

    const snap = NekoMaterials.snapshot();
    assert.equal('Q' in snap.custom_presets, false, 'deleted preset Q must not survive in CURRENT');
    assert.equal('P' in snap.custom_presets, true);
    assert.equal(snap.preset, 'custom');
    assert.equal(NekoMaterials.isDirty(), false);
    assert.deepEqual(Object.keys(NekoMaterials.submitPayload().custom_presets), []);
  }

  // 2. Stale pre-rename sync() arrives while rename_material_preset(A -> B) is in flight.
  {
    let resolveRename;
    const renameDeferred = new Promise((resolve) => { resolveRename = resolve; });
    const initial = makeBaseMaterials(18, {
      P: makePresetSpecParams(10),
      A: makePresetSpecParams(14),
    });
    initial.preset = 'A';
    const harness = createStudioHarness(initial, {
      showPrompt: () => 'B',
      entryHandler(entryId) {
        if (entryId === 'rename_material_preset') return renameDeferred;
      },
    });
    await harness.bootMaterials();
    const { NekoMaterials } = harness.window;
    NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

    const nav = harness.document.getElementById('mt-tabs');
    nav.children.find((b) => b.textContent === '预设与画质').click();
    const pane = harness.document.getElementById('mt-pane');
    const aWrap = harness.findDescendants(pane, (n) => n.classList.contains('mt-preset-wrap')).find((w) => {
      const b = harness.findDescendants(w, (n) => n.tagName === 'B')[0];
      return b && b.textContent === 'A';
    });
    const renameBtn = harness.findDescendants(aWrap, (n) => n.tagName === 'BUTTON' && n.textContent === '改名')[0];
    renameBtn.click();

    // Intervening stale sync() read pre-rename disk state {P, A} with preset='A'.
    NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

    const postRename = makeBaseMaterials(18, {
      P: makePresetSpecParams(10),
      B: makePresetSpecParams(14),
    });
    postRename.preset = 'B';
    resolveRename({ name: 'B', materials: postRename });
    await new Promise((resolve) => setImmediate(resolve));

    const snap = NekoMaterials.snapshot();
    assert.equal('A' in snap.custom_presets, false, 'old preset name A must not remain in CURRENT');
    assert.equal('B' in snap.custom_presets, true);
    assert.equal(snap.preset, 'B');
    assert.equal(NekoMaterials.isDirty(), false);
    assert.deepEqual(Object.keys(NekoMaterials.submitPayload().custom_presets), []);
  }
});

test('loader refreshes cached material pointer-follow and delay on host light/dark mode switch', () => {
  const attrs = new Map();
  const inlineProps = new Map();
  const observerRecords = [];
  const winListeners = new Map();
  const scheduledTimers = [];
  let nextTimerId = 1;

  const docEl = {
    get attributes() {
      return Array.from(attrs.entries()).map(([name, value]) => ({ name, value }));
    },
    style: {
      setProperty(k, v) { inlineProps.set(String(k), String(v)); },
      removeProperty(k) { inlineProps.delete(String(k)); },
      getPropertyValue(k) { return inlineProps.get(String(k)) || ''; },
    },
    setAttribute(k, v) {
      const key = String(k);
      attrs.set(key, String(v));
      for (const rec of observerRecords) {
        if (rec.target === docEl && (!rec.filter || rec.filter.includes(key))) {
          rec.cb([{ type: 'attributes', attributeName: key, target: docEl }]);
        }
      }
    },
    getAttribute(k) { return attrs.has(String(k)) ? attrs.get(String(k)) : null; },
    hasAttribute(k) { return attrs.has(String(k)); },
    removeAttribute(k) { attrs.delete(String(k)); },
    classList: { contains() { return false; } },
  };

  function makeStubEl(tag) {
    const elAttrs = new Map();
    const children = [];
    return {
      tagName: String(tag || '').toUpperCase(),
      id: '',
      textContent: '',
      children,
      parentNode: null,
      style: {
        setProperty() {},
        removeProperty() {},
        getPropertyValue() { return ''; },
      },
      setAttribute(k, v) { elAttrs.set(String(k), String(v)); },
      getAttribute(k) { return elAttrs.has(String(k)) ? elAttrs.get(String(k)) : null; },
      removeAttribute(k) { elAttrs.delete(String(k)); },
      appendChild(child) {
        child.parentNode = this;
        children.push(child);
        return child;
      },
      removeChild(child) {
        const idx = children.indexOf(child);
        if (idx >= 0) children.splice(idx, 1);
        child.parentNode = null;
        return child;
      },
    };
  }

  const head = makeStubEl('head');
  const body = makeStubEl('body');
  const byId = new Map();
  const origAppend = head.appendChild.bind(head);
  head.appendChild = (child) => {
    if (child && child.id) byId.set(child.id, child);
    return origAppend(child);
  };

  const doc = {
    readyState: 'complete',
    visibilityState: 'visible',
    documentElement: docEl,
    head,
    body,
    createElement(tag) { return makeStubEl(tag); },
    getElementById(id) { return byId.get(String(id)) || null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
    removeEventListener() {},
  };

  function FakeMutationObserver(cb) {
    this._cb = cb;
  }
  FakeMutationObserver.prototype.observe = function (target, opts) {
    observerRecords.push({
      target,
      filter: opts && opts.attributeFilter ? opts.attributeFilter : null,
      cb: this._cb,
    });
  };
  FakeMutationObserver.prototype.disconnect = function () {};

  let computedStyleCalls = 0;
  const win = {
    innerWidth: 800,
    innerHeight: 400,
    location: { origin: 'http://127.0.0.1:48911', href: 'http://127.0.0.1:48911/', pathname: '/' },
    document: doc,
    MutationObserver: FakeMutationObserver,
    getComputedStyle(el) {
      computedStyleCalls += 1;
      const dark = el.getAttribute('data-theme') === 'dark';
      return {
        getPropertyValue(prop) {
          if (prop === '--nts-mt-mouse-follow') return dark ? '1' : '0';
          if (prop === '--nts-mt-mouse-delay') return dark ? '25' : '90';
          return '';
        },
      };
    },
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, new Set());
      winListeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      const set = winListeners.get(type);
      if (set) set.delete(fn);
    },
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      scheduledTimers.push({ id, fn, delay });
      return id;
    },
    clearTimeout() {},
    setInterval() { return nextTimerId++; },
    clearInterval() {},
    localStorage: {
      getItem() { return null; },
      setItem() {},
      removeItem() {},
    },
    sessionStorage: {
      getItem() { return null; },
      setItem() {},
      removeItem() {},
    },
    fetch() { return new Promise(() => {}); },
    dispatchEvent(ev) {
      const set = winListeners.get(ev.type);
      if (set) for (const fn of Array.from(set)) fn(ev);
    },
  };
  win.window = win;
  win.top = win;
  win.self = win;

  const context = vm.createContext({
    window: win,
    self: win,
    document: doc,
    navigator: { userAgent: 'node-test' },
    location: win.location,
    localStorage: win.localStorage,
    sessionStorage: win.sessionStorage,
    MutationObserver: FakeMutationObserver,
    fetch: win.fetch,
    setTimeout: win.setTimeout,
    clearTimeout: win.clearTimeout,
    setInterval: win.setInterval,
    clearInterval: win.clearInterval,
    console: { info() {}, warn() {}, log() {}, error() {} },
    Promise,
    JSON,
    Object,
    Array,
    String,
    Number,
    Boolean,
    Math,
    Date,
    RegExp,
    Error,
    isNaN,
    isFinite,
    parseFloat,
    parseInt,
    encodeURIComponent,
  });

  vm.runInContext(loaderSource, context, { filename: 'static/theme-studio/loader/neko-theme-studio.js' });
  assert.ok(win.NekoThemeStudio && typeof win.NekoThemeStudio.apply === 'function');

  // Apply palette while host is in light mode (--nts-mt-mouse-follow: 0).
  win.NekoThemeStudio.apply({
    schema: 1,
    enabled: true,
    name: 'PerModePointer',
    vars: { '--nts-chat-bg': '#ffffff' },
    dark_vars: { '--nts-chat-bg': '#101010' },
    material_vars: {
      light: { '--nts-mt-mouse-follow': '0', '--nts-mt-mouse-delay': '90' },
      dark: { '--nts-mt-mouse-follow': '1', '--nts-mt-mouse-delay': '25' },
    },
    material_attrs: { 'data-nts-mt': 'on' },
  });
  assert.equal(docEl.getAttribute('data-nts-mt'), 'on');

  // In light mode, pointermove must be ignored.
  scheduledTimers.length = 0;
  win.dispatchEvent({ type: 'pointermove', clientX: 600, clientY: 100 });
  assert.equal(scheduledTimers.length, 0);
  assert.equal(inlineProps.has('--nts-mt-mx'), false);

  // Unrelated html class mutations must not trigger extra getComputedStyle reads.
  const callsAfterApply = computedStyleCalls;
  docEl.setAttribute('class', 'resizing');
  assert.equal(computedStyleCalls, callsAfterApply);

  // Switch host to dark mode without re-calling apply(): MutationObserver refreshes cached follow & delay.
  docEl.setAttribute('data-theme', 'dark');
  assert.equal(computedStyleCalls, callsAfterApply + 1);
  win.dispatchEvent({ type: 'pointermove', clientX: 600, clientY: 100 });
  assert.equal(scheduledTimers.length, 1);
  assert.equal(scheduledTimers[0].delay, 25);
  scheduledTimers.shift().fn();
  assert.equal(inlineProps.get('--nts-mt-mx'), '75.00%');
  assert.equal(inlineProps.get('--nts-mt-my'), '25.00%');
  assert.equal(inlineProps.has('--nts-mt-light-angle'), true);

  // Switching back to light mode disables pointer tracking and clears stale inline pointer variables.
  docEl.setAttribute('data-theme', 'light');
  assert.equal(inlineProps.has('--nts-mt-mx'), false);
  assert.equal(inlineProps.has('--nts-mt-my'), false);
  assert.equal(inlineProps.has('--nts-mt-light-angle'), false);
  win.dispatchEvent({ type: 'pointermove', clientX: 200, clientY: 300 });
  assert.equal(scheduledTimers.length, 0);
});

test('an older palette response cannot replace a theme switch readback or later drafts', async () => {
  const original = {
    name: 'Original',
    enabled: true,
    vars: { '--nts-accent': '#112233' },
    dark_vars: {},
    materials: makeBaseMaterials(22, {}),
  };
  const switched = {
    ...original,
    name: 'Switched',
    vars: { '--nts-accent': '#334455' },
    materials: makeBaseMaterials(37, {}),
  };
  const harness = createStudioHarness(original.materials);
  mountPanelDomStubs(harness);
  await harness.bootMaterials();
  const { NekoMaterials, __ntsPanel: panel } = harness.window;
  let finishOld;
  const delayed = new Promise((resolve) => { finishOld = resolve; });
  let reads = 0;
  harness.setFetchHandler(async (url) => {
    let result = {};
    if (String(url).endsWith('/run/get_theme')) {
      reads += 1;
      if (reads === 1) {
        await delayed;
        result = original;
      } else {
        result = switched;
      }
    } else if (String(url).endsWith('/run/apply_saved_theme')) {
      result = { theme: { name: switched.name }, material_applied: true };
    }
    return { ok: true, status: 200, async json() { return { ok: true, result: structuredClone(result) }; } };
  });

  const oldRead = panel.reloadPalette({});
  try {
    await panel.applyLibraryItem({ id: 'switched', name: switched.name });
    assert.equal(reads, 2);
    assert.equal(panel.state.palette.name, switched.name);
    assert.equal(NekoMaterials.snapshot().global.blur, 37);
    panel.markEdited('--nts-accent', '#abcdef');
  } finally {
    finishOld();
  }

  assert.equal(await oldRead, null);
  assert.equal(panel.state.palette.name, switched.name);
  assert.equal(harness.themeNameInput.value, switched.name);
  assert.equal(NekoMaterials.snapshot().global.blur, 37);
  assert.equal(panel.externalSyncState.lastSignature, panel.paletteSignature(switched));
  assert.equal(panel.state.edited.light['--nts-accent'], '#abcdef');
});

test('a superseded read failure keeps the newer read loading and reports no error', async () => {
  const harness = createStudioHarness(makeBaseMaterials(22, {}));
  mountPanelDomStubs(harness);
  const panel = harness.window.__ntsPanel;
  const requests = [];
  harness.setFetchHandler((url) => {
    if (String(url).endsWith('/run/get_theme')) {
      return new Promise((resolve, reject) => { requests.push({ resolve, reject }); });
    }
    return Promise.resolve({ ok: true, status: 200, async json() { return { ok: true, result: {} }; } });
  });
  const oldRead = panel.reloadPalette({});
  const latestRead = panel.reloadPalette({});
  requests[0].reject(new Error('Old response failed'));
  assert.equal(await oldRead, null);
  assert.equal(harness.document.body.classList.contains('is-loading'), true);
  assert.doesNotMatch(harness.document.getElementById('notice-text').textContent, /Old response failed/);

  const latest = { name: 'Latest', enabled: true, vars: {}, dark_vars: {} };
  requests[1].resolve({ ok: true, status: 200, async json() { return { ok: true, result: latest }; } });
  assert.equal((await latestRead).name, latest.name);
  assert.equal(panel.state.palette.name, latest.name);
  assert.equal(harness.document.body.classList.contains('is-loading'), false);
});

test('a late external probe cannot start a readback after a manual reload', async () => {
  const harness = createStudioHarness(makeBaseMaterials(22, {}));
  mountPanelDomStubs(harness);
  const panel = harness.window.__ntsPanel;
  let finishProbe;
  const pendingProbe = new Promise((resolve) => { finishProbe = resolve; });
  let reads = 0;
  const latest = { name: 'Latest', enabled: true, vars: { '--nts-accent': '#334455' }, dark_vars: {} };
  harness.setFetchHandler(async (url) => {
    if (String(url).includes('/theme.json?')) {
      await pendingProbe;
      return { ok: true, status: 200, async json() { return { ...latest, name: 'Old' }; } };
    }
    if (String(url).endsWith('/run/get_theme')) reads += 1;
    return { ok: true, status: 200, async json() { return { ok: true, result: latest }; } };
  });
  const probe = panel.checkExternalChange();
  try {
    assert.equal((await panel.reloadPalette({})).name, latest.name);
  } finally {
    finishProbe();
  }
  assert.equal(await probe, false);
  assert.equal(reads, 1);
  assert.equal(panel.externalSyncState.lastSignature, panel.paletteSignature(latest));
});

test('reloadPalette with preserveInFlight keeps only post-click edits, resets undo/invalid state, and wholesale discardEdits overwrites cleanly', async () => {
  const initialMaterials = makeBaseMaterials(22, {});
  initialMaterials.global.opacity = 0.8;
  initialMaterials.global.saturation = 1.0;
  const harness = createStudioHarness(initialMaterials, {
    extraParams: [
      { key: 'opacity', section: 'global', kind: 'number', min: 0, max: 1, step: 0.05, default: 0.8, label: '不透明度' },
      { key: 'saturation', section: 'global', kind: 'number', min: 0, max: 2, step: 0.1, default: 1.0, label: '饱和度' },
    ],
  });
  mountPanelDomStubs(harness);
  await harness.bootMaterials();
  const { NekoMaterials, __ntsPanel } = harness.window;

  const makeMat = (blur, opacity, saturation) => {
    const m = makeBaseMaterials(blur, {});
    m.global.opacity = opacity;
    m.global.saturation = saturation;
    return m;
  };

  const baseDiskPalette = {
    name: 'Initial',
    enabled: true,
    vars: { '--nts-accent': '#111111', '--nts-link': '#222222' },
    dark_vars: {},
    materials: makeMat(22, 0.8, 1.0),
    updated_at: '2026-11-29T10:00:00Z',
  };
  __ntsPanel.state.palette = JSON.parse(JSON.stringify(baseDiskPalette));
  __ntsPanel.renderMeta({ discard: true });
  NekoMaterials.sync(baseDiskPalette);

  let resolveGetTheme;
  let pendingPalette = {
    name: 'FromDisk',
    enabled: true,
    vars: { '--nts-accent': '#111111', '--nts-link': '#222222' },
    dark_vars: {},
    materials: makeMat(22, 0.8, 1.0),
    updated_at: '2026-11-29T10:01:00Z',
  };
  harness.setFetchHandler((url) => {
    if (String(url).endsWith('/run/get_theme')) {
      return new Promise((resolve) => {
        resolveGetTheme = () => resolve({
          ok: true,
          status: 200,
          async json() { return { ok: true, result: JSON.parse(JSON.stringify(pendingPalette)) }; },
        });
      });
    }
    return Promise.resolve({ ok: true, status: 200, async json() { return { ok: true, result: {} }; } });
  });

  const getRanges = () => {
    const nav = harness.document.getElementById('mt-tabs');
    nav.children.find((b) => b.textContent === '基础材质').click();
    const pane = harness.document.getElementById('mt-pane');
    return harness.findDescendants(pane, (n) => n.tagName === 'INPUT' && n.getAttribute('type') === 'range');
  };

  // Case 1: Clean panel clicks Reload; user edits name, toggle, accent, and blur while get_theme is pending.
  const reloadPromise = __ntsPanel.reloadPalette({ discardEdits: true, preserveInFlight: true });

  harness.themeNameInput.value = 'EditedDuringReload';
  harness.themeEnabledInput.checked = false;
  __ntsPanel.markEdited('--nts-accent', '#abcdef');

  const [, blurRange1] = getRanges();
  assert.ok(blurRange1, 'expected blur slider');
  blurRange1.value = '37';
  blurRange1.dispatchEvent({ type: 'input' });

  resolveGetTheme();
  await reloadPromise;

  assert.equal(harness.themeNameInput.value, 'EditedDuringReload');
  assert.equal(__ntsPanel.state.metaName, 'FromDisk');
  assert.equal(harness.themeEnabledInput.checked, false);
  assert.equal(__ntsPanel.state.metaEnabled, true);
  assert.equal(__ntsPanel.state.edited.light['--nts-accent'], '#abcdef');
  assert.equal(NekoMaterials.snapshot().global.blur, 37);
  assert.equal(NekoMaterials.isDirty(), true);

  // Case 2: Confirmed pre-reload drafts (link, name, blur, saturation) are discarded even when other fields
  // (accent, opacity) are edited in flight; undo stack resets so Ctrl+Z cannot restore discarded link;
  // in-flight edit matching new disk value is pruned; stats.discarded reflects actual discarded items.
  __ntsPanel.markEdited('--nts-link', '#999999');
  harness.themeNameInput.value = 'PreReloadDraft';
  const [, blurPre2, satPre2] = getRanges();
  blurPre2.value = '40';
  blurPre2.dispatchEvent({ type: 'input' });
  satPre2.value = '1.6';
  satPre2.dispatchEvent({ type: 'input' });
  assert.equal(NekoMaterials.snapshot().global.blur, 40);
  assert.equal(NekoMaterials.snapshot().global.saturation, 1.6);

  pendingPalette = {
    name: 'DiskSecond',
    enabled: true,
    vars: { '--nts-accent': '#111111', '--nts-link': '#222222', '--nts-topbar-bg': '#333333' },
    dark_vars: {},
    materials: makeMat(22, 0.8, 1.0),
    updated_at: '2026-11-29T10:02:00Z',
  };
  const stats2 = { discarded: 0 };
  const reloadPromise2 = __ntsPanel.reloadPalette({ discardEdits: true, preserveInFlight: true, stats: stats2 });

  // Edit --nts-accent (differs from disk), --nts-topbar-bg (matches new disk value), and material opacity in flight.
  __ntsPanel.markEdited('--nts-accent', '#fedcba');
  __ntsPanel.markEdited('--nts-topbar-bg', '#333333');
  const [opacityMid2] = getRanges();
  opacityMid2.value = '0.5';
  opacityMid2.dispatchEvent({ type: 'input' });

  resolveGetTheme();
  await reloadPromise2;

  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-link'), false);
  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-topbar-bg'), false);
  assert.equal(__ntsPanel.state.edited.light['--nts-accent'], '#fedcba');
  assert.equal(harness.themeNameInput.value, 'DiskSecond');
  assert.equal(harness.themeEnabledInput.checked, true);
  // Pre-reload blur=40 and saturation=1.6 reset to disk while in-flight opacity=0.5 is preserved.
  const matAfter2 = NekoMaterials.snapshot();
  assert.equal(matAfter2.global.blur, 22);
  assert.equal(matAfter2.global.saturation, 1.0);
  assert.equal(matAfter2.global.opacity, 0.5);
  assert.equal(NekoMaterials.isDirty(), true);
  // Discarded: --nts-link + name + enabled + materials (4 items); --nts-accent was re-edited in flight.
  assert.equal(stats2.discarded, 4);
  // Undo stack was reset at the reload boundary: Ctrl+Z must not resurrect discarded --nts-link.
  assert.equal(__ntsPanel.undoState.past.length, 0);
  __ntsPanel.undoStep();
  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-link'), false);

  // Case 3: Invalid text typed into an unset color row during Reload clears both DOM invalid class and invalidRowCount.
  const fakeRowEl = harness.createNode('div');
  const fakeHex = harness.createNode('input');
  const fakeColor = harness.createNode('input');
  const fakeAlpha = harness.createNode('input');
  const fakeAlphaVal = harness.createNode('span');
  __ntsPanel.rowsByKey['--nts-chat-bg'] = {
    item: { key: '--nts-chat-bg', type: 'color', label: '聊天背景' },
    rowEl: fakeRowEl,
    hexInput: fakeHex,
    colorInput: fakeColor,
    alpha: fakeAlpha,
    alphaVal: fakeAlphaVal,
  };
  const reloadPromise3 = __ntsPanel.reloadPalette({ discardEdits: true, preserveInFlight: true });
  fakeHex.value = 'not-a-color';
  fakeHex.classList.add('is-bad');
  fakeHex.setAttribute('aria-invalid', 'true');
  __ntsPanel.markRowInvalid('--nts-chat-bg', true);
  assert.equal(__ntsPanel.invalidRowCount(), 1);

  resolveGetTheme();
  await reloadPromise3;

  assert.equal(fakeHex.value, '');
  assert.equal(fakeHex.classList.contains('is-bad'), false);
  assert.equal(fakeHex.getAttribute('aria-invalid'), null);
  assert.equal(__ntsPanel.invalidRowCount(), 0);
  // Also verify syncRow() directly clears invalid markers on empty color rows outside Reload.
  fakeHex.value = 'bad-again';
  fakeHex.classList.add('is-bad');
  fakeHex.setAttribute('aria-invalid', 'true');
  __ntsPanel.markRowInvalid('--nts-chat-bg', true);
  __ntsPanel.syncRow('--nts-chat-bg');
  assert.equal(fakeHex.value, '');
  assert.equal(fakeHex.classList.contains('is-bad'), false);
  assert.equal(fakeHex.getAttribute('aria-invalid'), null);
  assert.equal(__ntsPanel.invalidRowCount(), 0);
  delete __ntsPanel.rowsByKey['--nts-chat-bg'];

  // Case 4: Wholesale replacement (discardEdits without preserveInFlight, used by applyLibraryItem / reset / import)
  // always replaces materials with the new theme even if a slider is touched during readback.
  pendingPalette = {
    name: 'SwitchedTheme',
    enabled: true,
    vars: { '--nts-accent': '#00aa88' },
    dark_vars: {},
    materials: makeMat(35, 0.6, 1.4),
    updated_at: '2026-11-29T10:03:00Z',
  };
  const reloadWholesale = __ntsPanel.reloadPalette({ silent: true, discardEdits: true });
  const [, blurWholesale] = getRanges();
  blurWholesale.value = '50';
  blurWholesale.dispatchEvent({ type: 'input' });
  resolveGetTheme();
  await reloadWholesale;

  const matAfterSwitch = NekoMaterials.snapshot();
  assert.equal(matAfterSwitch.global.blur, 35);
  assert.equal(matAfterSwitch.global.opacity, 0.6);
  assert.equal(matAfterSwitch.global.saturation, 1.4);
  assert.equal(NekoMaterials.isDirty(), false);
  assert.deepEqual(Object.keys(__ntsPanel.state.edited.light), []);
});

test('discarding edits via Reload, Undo, or Revert clears rowValidCacheByMode so invalid blur does not resurrect them', async () => {
  const initialMaterials = makeBaseMaterials(22, {});
  const harness = createStudioHarness(initialMaterials);
  mountPanelDomStubs(harness);
  const { __ntsPanel } = harness.window;

  const fontItem = { key: '--nts-font-size', type: 'length', label: '基准字号', native: '14px' };
  const radiusItem = { key: '--nts-radius', type: 'length', label: '圆角', native: '12px' };
  const countNode = harness.createNode('span');
  const fontRowEl = __ntsPanel.buildRow(fontItem, countNode);
  const radiusRowEl = __ntsPanel.buildRow(radiusItem, countNode);
  const fontInput = __ntsPanel.rowsByKey['--nts-font-size'].textInput;
  const radiusInput = __ntsPanel.rowsByKey['--nts-radius'].textInput;
  assert.ok(fontRowEl && radiusRowEl && fontInput && radiusInput);

  let diskPalette = {
    name: 'CacheTest',
    enabled: true,
    vars: { '--nts-font-size': '14px', '--nts-radius': '12px' },
    dark_vars: {},
    materials: makeBaseMaterials(22, {}),
    updated_at: '2026-11-30T00:00:00Z',
  };
  let resolveGetTheme;
  harness.setFetchHandler((url) => {
    if (String(url).endsWith('/run/get_theme')) {
      return new Promise((resolve) => {
        resolveGetTheme = () => resolve({
          ok: true,
          status: 200,
          async json() { return { ok: true, result: JSON.parse(JSON.stringify(diskPalette)) }; },
        });
      });
    }
    return Promise.resolve({ ok: true, status: 200, async json() { return { ok: true, result: {} }; } });
  });

  __ntsPanel.state.palette = JSON.parse(JSON.stringify(diskPalette));
  __ntsPanel.state.edited = { light: {}, dark: {} };
  __ntsPanel.state.cleared = { light: {}, dark: {} };
  __ntsPanel.state.mode = 'light';
  __ntsPanel.syncAll();

  // Case 1 (preserveInFlight Reload): edit --nts-font-size to 24px, click Reload to discard it,
  // edit --nts-radius to 20px in flight, then blur invalid text on BOTH rows.
  // Discarded --nts-font-size must roll back to disk 14px (absent from state.edited);
  // retained in-flight --nts-radius must roll back to its retained 20px.
  fontInput.value = '24px';
  fontInput.dispatchEvent({ type: 'change' });
  assert.equal(__ntsPanel.state.edited.light['--nts-font-size'], '24px');

  const p1 = __ntsPanel.reloadPalette({ discardEdits: true, preserveInFlight: true });
  radiusInput.value = '20px';
  radiusInput.dispatchEvent({ type: 'change' });
  resolveGetTheme();
  await p1;

  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-font-size'), false);
  assert.equal(__ntsPanel.state.edited.light['--nts-radius'], '20px');

  fontInput.value = 'not-a-length';
  fontInput.dispatchEvent({ type: 'change' });
  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-font-size'), false);
  assert.equal(fontInput.value, '14px');
  assert.equal(__ntsPanel.invalidRowCount(), 0);

  radiusInput.value = 'bad-radius';
  radiusInput.dispatchEvent({ type: 'change' });
  assert.equal(__ntsPanel.state.edited.light['--nts-radius'], '20px');
  assert.equal(radiusInput.value, '20px');

  // Case 2 (wholesale Reload discard): discard --nts-radius too; invalid blur must not resurrect 20px.
  const p2 = __ntsPanel.reloadPalette({ silent: true, discardEdits: true });
  resolveGetTheme();
  await p2;

  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-radius'), false);
  radiusInput.value = 'bad-radius-2';
  radiusInput.dispatchEvent({ type: 'change' });
  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-radius'), false);
  assert.equal(radiusInput.value, '12px');

  // Case 3 (Undo): edit --nts-font-size to 28px, undo back to clean, then invalid blur stays clean.
  fontInput.value = '28px';
  fontInput.dispatchEvent({ type: 'change' });
  assert.equal(__ntsPanel.state.edited.light['--nts-font-size'], '28px');
  __ntsPanel.undoStep();
  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-font-size'), false);
  fontInput.value = 'bad-after-undo';
  fontInput.dispatchEvent({ type: 'change' });
  assert.equal(Object.prototype.hasOwnProperty.call(__ntsPanel.state.edited.light, '--nts-font-size'), false);
  assert.equal(fontInput.value, '14px');
});

test('reverting the current mode discards its rollback value and preserves the other mode', () => {
  const harness = createStudioHarness(makeBaseMaterials(22, {}));
  mountPanelDomStubs(harness);
  const panel = harness.window.__ntsPanel;
  const key = '--nts-radius';
  panel.state.palette = { vars: { [key]: '12px' }, dark_vars: { [key]: '14px' } };
  panel.buildRow({ key, type: 'length', label: 'Radius' }, harness.createNode('span'));
  const input = panel.rowsByKey[key].textInput;
  function change(value) {
    input.value = value;
    input.dispatchEvent({ type: 'change' });
  }

  panel.state.mode = 'dark';
  change('24px');
  panel.state.mode = 'light';
  change('20px');
  harness.revertMode();
  change('bad');
  assert.equal(input.value, '12px');
  assert.deepEqual(Object.keys(panel.state.edited.light), []);

  panel.state.mode = 'dark';
  change('bad');
  assert.equal(input.value, '24px');
  assert.equal(panel.state.edited.dark[key], '24px');
});

test('schedule preview only promises a switch when the selected theme is available', () => {
  const harness = createStudioHarness(makeBaseMaterials(22, {}));
  const panel = harness.window.__ntsPanel;
  const now = harness.createNode('div');
  now.id = 'schedule-now';
  panel.scheduleState.schedule.enabled = true;
  panel.scheduleState.now = { day_kind: 'weekend', hour: 13, zone: 'day', theme_id: 'deleted' };
  // An empty weekend table can select a missing weekday theme.
  panel.scheduleState.stale = [{ day_kind: 'weekday', zone: 'day', theme_id: 'deleted' }];
  panel.renderSchedule();
  assert.match(now.textContent, /不在仓库里/);
  assert.doesNotMatch(now.textContent, /到点会切到/);

  panel.libraryState.items = [{ id: 'available', name: 'Amber' }];
  panel.scheduleState.now.theme_id = 'available';
  panel.renderSchedule();
  assert.match(now.textContent, /到点会切到「Amber」/);
});

test('saving a schedule uses the returned slot and stale list despite an older refresh', async () => {
  const harness = createStudioHarness(makeBaseMaterials(22, {}));
  mountPanelDomStubs(harness);
  const panel = harness.window.__ntsPanel;
  const now = harness.createNode('div');
  now.id = 'schedule-now';
  const enabled = harness.createNode('input');
  enabled.id = 'schedule-enabled';
  enabled.type = 'checkbox';
  const rows = harness.createNode('div');
  rows.id = 'schedule-rows';
  rows.querySelectorAll = () => harness.findDescendants(rows, (node) => node.classList.contains('schedule-select'));
  harness.document.querySelectorAll = rows.querySelectorAll;

  const oldSchedule = { enabled: false, zones: {}, weekend_zones: {} };
  const oldSlots = {
    schedule: oldSchedule,
    now: { day_kind: 'weekday', hour: 13, zone: 'day', theme_id: 'amber-dusk' },
    stale: [{ day_kind: 'weekday', zone: 'day', theme_id: 'amber-dusk' }],
  };
  panel.scheduleState.schedule = oldSchedule;
  panel.scheduleState.stale = oldSlots.stale;
  panel.scheduleState.loaded = true;
  panel.libraryState.items = [{ id: 'amber-dusk', name: 'Amber' }];
  panel.renderSchedule();
  enabled.checked = true;
  rows.querySelectorAll().find((node) => node.getAttribute('data-zone') === 'day').value = 'amber-dusk';

  let finishRefresh;
  const oldRefresh = new Promise((resolve) => { finishRefresh = resolve; });
  let sentSchedule;
  harness.setFetchHandler(async (url, options) => {
    let result = {};
    if (String(url).endsWith('/run/get_schedule')) {
      await oldRefresh;
      result = oldSlots;
    } else if (String(url).endsWith('/run/save_schedule')) {
      sentSchedule = JSON.parse(options.body);
      result = {
        schedule: { enabled: true, zones: { day: 'amber-dusk' }, weekend_zones: {} },
        now: oldSlots.now,
        stale: [],
        applied: { action: 'applied', theme_id: 'amber-dusk', theme: { name: 'Amber' } },
      };
    } else if (String(url).endsWith('/run/get_theme')) {
      result = { name: 'Amber', enabled: true, vars: {}, dark_vars: {} };
    }
    return { ok: true, status: 200, async json() { return { ok: true, result }; } };
  });

  const refreshing = panel.refreshSchedule();
  try {
    await panel.saveSchedule();
    assert.equal(sentSchedule.enabled, true);
    assert.equal(sentSchedule.zones.day, 'amber-dusk');
    assert.match(now.textContent, /到点会切到「Amber」/);
  } finally {
    finishRefresh();
  }
  assert.equal(await refreshing, null);
  assert.equal(panel.scheduleState.schedule.enabled, true);
  assert.equal(panel.scheduleState.stale.length, 0);
  assert.match(now.textContent, /到点会切到「Amber」/);
});

test('loader self-upgrade reload defers on React streaming/sending and compact preview streaming markers', async () => {
  let fakeNow = 100000;
  let pollFn = null;
  let reloadCalls = 0;
  const sessionMap = new Map();
  let activeNodes = [];

  const matchesSimpleSelector = (node, sel) => {
    const trimmed = sel.trim();
    if (!trimmed) return false;
    if (trimmed.startsWith('#')) return node.id === trimmed.slice(1);
    if (trimmed.startsWith('.')) return (node.classes || []).includes(trimmed.slice(1));
    const attrMatch = /^\[([a-z0-9-]+)(?:="([^"]*)")?\]$/i.exec(trimmed);
    if (attrMatch) {
      const attrs = node.attrs || {};
      if (!Object.prototype.hasOwnProperty.call(attrs, attrMatch[1])) return false;
      return attrMatch[2] === undefined ? true : attrs[attrMatch[1]] === attrMatch[2];
    }
    return false;
  };

  const head = {
    children: [],
    appendChild(node) { this.children.push(node); return node; },
  };
  const docEl = {
    attributes: new Map([['data-theme', 'light']]),
    style: { setProperty() {}, removeProperty() {} },
    getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; },
    setAttribute(name, val) { this.attributes.set(name, String(val)); },
    removeAttribute(name) { this.attributes.delete(name); },
  };
  const doc = {
    documentElement: docEl,
    head,
    body: { classList: { contains() { return false; } } },
    visibilityState: 'visible',
    readyState: 'complete',
    getElementById() { return null; },
    querySelector(selector) {
      const parts = String(selector || '').split(',');
      for (const node of activeNodes) {
        if (parts.some((part) => matchesSimpleSelector(node, part))) return node;
      }
      return null;
    },
    querySelectorAll() { return []; },
    createElement(tag) {
      return { tagName: String(tag).toUpperCase(), id: '', textContent: '', setAttribute() {}, getAttribute() { return null; } };
    },
    addEventListener() {},
    removeEventListener() {},
  };

  const win = {
    location: {
      origin: 'http://127.0.0.1:48911',
      href: 'http://127.0.0.1:48911/chat',
      pathname: '/chat',
      reload() { reloadCalls += 1; },
    },
    innerWidth: 800,
    innerHeight: 600,
    matchMedia() { return { matches: false, addEventListener() {} }; },
    getComputedStyle() { return { getPropertyValue() { return ''; } }; },
    addEventListener() {},
    removeEventListener() {},
    setTimeout() { return 1; },
    clearTimeout() {},
    setInterval(fn, delay) { if (delay === 1500) pollFn = fn; return 1; },
    clearInterval() {},
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    sessionStorage: {
      getItem(k) { return sessionMap.has(k) ? sessionMap.get(k) : null; },
      setItem(k, v) { sessionMap.set(k, String(v)); },
      removeItem(k) { sessionMap.delete(k); },
    },
    fetch() {
      return Promise.resolve({
        ok: true,
        status: 200,
        json() {
          return Promise.resolve({
            schema: 1,
            enabled: true,
            name: 'UpgradeCheck',
            vars: {},
            dark_vars: {},
            loader_version: '9.9.9',
          });
        },
      });
    },
  };
  win.window = win;
  win.top = win;
  win.self = win;

  class FakeDate extends Date {
    static now() { return fakeNow; }
  }

  const context = vm.createContext({
    window: win,
    self: win,
    document: doc,
    navigator: { userAgent: 'node-test' },
    location: win.location,
    localStorage: win.localStorage,
    sessionStorage: win.sessionStorage,
    fetch: win.fetch,
    setTimeout: win.setTimeout,
    clearTimeout: win.clearTimeout,
    setInterval: win.setInterval,
    clearInterval: win.clearInterval,
    console: { info() {}, warn() {}, log() {}, error() {} },
    Promise,
    JSON,
    Object,
    Array,
    String,
    Number,
    Boolean,
    Math,
    Date: FakeDate,
    RegExp,
    Error,
    isNaN,
    isFinite,
    parseFloat,
    parseInt,
    encodeURIComponent,
  });

  // Start with a streaming message mounted so boot's initial fetchPalette() populates
  // assetMeta.loaderVersion='9.9.9' without triggering an immediate boot reload.
  activeNodes = [
    { id: 'react-chat-window-root' },
    { attrs: { 'data-message-status': 'streaming' } },
  ];
  vm.runInContext(loaderSource, context, { filename: 'static/theme-studio/loader/neko-theme-studio.js' });
  assert.ok(typeof pollFn === 'function', 'expected loader to register polling callback');
  await new Promise((resolve) => setImmediate(resolve));

  // 1. Full chat streaming reply (MessageBubble.tsx data-message-status="streaming") defers reload.
  fakeNow += 61000;
  pollFn();
  assert.equal(reloadCalls, 0);
  assert.equal(sessionMap.size, 0);

  // 2. User message currently sending (data-message-status="sending") defers reload.
  activeNodes = [
    { id: 'react-chat-window-root' },
    { attrs: { 'data-message-status': 'sending' } },
  ];
  fakeNow += 61000;
  pollFn();
  assert.equal(reloadCalls, 0);
  assert.equal(sessionMap.size, 0);

  // 3. Compact capsule live streaming preview (data-compact-preview-streaming="true") defers reload.
  activeNodes = [
    { id: 'react-chat-window-root' },
    { attrs: { 'data-compact-preview-streaming': 'true' } },
  ];
  fakeNow += 61000;
  pollFn();
  assert.equal(reloadCalls, 0);
  assert.equal(sessionMap.size, 0);

  // 4. Live microphone / voice session flags defer reload even when text messages are settled.
  activeNodes = [
    { id: 'react-chat-window-root' },
    { attrs: { 'data-message-status': 'sent' } },
    { attrs: { 'data-compact-preview-streaming': 'false' } },
  ];
  const liveMicStates = [
    () => { win.isRecording = true; win.isMicStarting = false; win.appState = null; },
    () => { win.isRecording = false; win.isMicStarting = true; win.appState = null; },
    () => { win.isRecording = false; win.isMicStarting = false; win.appState = { isRecording: true }; },
    () => { win.isRecording = false; win.isMicStarting = false; win.appState = { voiceStartPending: true }; },
    () => { win.isRecording = false; win.isMicStarting = false; win.appState = { voiceChatActive: true }; },
    () => { win.isRecording = false; win.isMicStarting = false; win.appState = { stream: { id: 'live-stream' } }; },
    () => { win.isRecording = false; win.isMicStarting = false; win.appState = { gameVoiceSttListening: true }; },
    () => { win.isRecording = false; win.isMicStarting = false; win.appState = { gameVoiceSttCapturing: true }; },
  ];
  for (const enterState of liveMicStates) {
    enterState();
    fakeNow += 61000;
    pollFn();
    assert.equal(reloadCalls, 0);
    assert.equal(sessionMap.size, 0);
  }

  // 5. Once messages are settled and live mic flags are off, the next tick reloads and records the guard.
  win.isRecording = false;
  win.isMicStarting = false;
  win.appState = {
    isRecording: false,
    voiceChatActive: false,
    voiceStartPending: false,
    stream: null,
    gameVoiceSttListening: false,
    gameVoiceSttCapturing: false,
  };
  fakeNow += 61000;
  pollFn();
  assert.equal(reloadCalls, 1);
  assert.equal(sessionMap.size, 1);
});

test('saving a material preset in dark mode captures dark overrides and reapplies them cleanly', async () => {
  const initial = makeBaseMaterials(22, {});
  const harness = createStudioHarness(initial);
  await harness.bootMaterials();
  const { NekoMaterials } = harness.window;
  NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

  // Switch the material editor into dark mode and override blur 22 -> 37.
  const modeSelect = harness.document.getElementById('mt-mode');
  assert.ok(modeSelect, 'expected #mt-mode light/dark selector in materials header');
  modeSelect.value = 'dark';
  modeSelect.dispatchEvent({ type: 'change' });

  const nav = harness.document.getElementById('mt-tabs');
  nav.children.find((b) => b.textContent === '基础材质').click();
  const pane = harness.document.getElementById('mt-pane');
  const blurRange = harness.findDescendants(
    pane,
    (n) => n.tagName === 'INPUT' && n.getAttribute('type') === 'range',
  )[0];
  assert.ok(blurRange, 'expected blur range slider');
  blurRange.value = '37';
  blurRange.dispatchEvent({ type: 'input' });

  assert.equal(NekoMaterials.snapshot().global.blur, 22);
  assert.equal(NekoMaterials.snapshot().dark.global.blur, 37);

  // Save as custom preset while still in dark mode.
  nav.children.find((b) => b.textContent === '预设与画质').click();
  const nameInput = harness.document.getElementById('mt-preset-name');
  assert.ok(nameInput, 'expected #mt-preset-name input');
  nameInput.value = 'DarkGlass';
  const saveBtn = harness.findDescendants(
    pane,
    (n) => n.tagName === 'BUTTON' && n.textContent === '存为预设',
  )[0];
  assert.ok(saveBtn, 'expected save preset button');
  saveBtn.click();

  const afterSave = NekoMaterials.snapshot();
  assert.equal(afterSave.custom_presets.DarkGlass.global.blur, 37);

  // Applying the saved preset card clears dark overrides while keeping the saved dark blur (37), not 22.
  NekoMaterials.applyPreset('DarkGlass');
  const afterApply = NekoMaterials.snapshot();
  assert.equal(afterApply.global.blur, 37);
  assert.deepEqual(afterApply.dark, {});
});

test('materials panel blocks adding a new custom preset past custom_presets_max while allowing overwrite', async () => {
  const initial = makeBaseMaterials(22, {
    PresetOne: makePresetSpecParams(18),
    PresetTwo: makePresetSpecParams(24),
  });
  const harness = createStudioHarness(initial, {
    specExtra: {
      custom_presets_max: 2,
      custom_presets_limit_message: 'Custom preset limit reached (2)',
    },
  });
  const toasts = [];
  harness.window.NekoPanel.toast = (msg, kind) => { toasts.push({ msg, kind }); };
  await harness.bootMaterials();
  const { NekoMaterials } = harness.window;
  NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

  const nav = harness.document.getElementById('mt-tabs');
  nav.children.find((b) => b.textContent === '预设与画质').click();
  const pane = harness.document.getElementById('mt-pane');
  const nameInput = harness.document.getElementById('mt-preset-name');
  const saveBtn = harness.findDescendants(
    pane,
    (n) => n.tagName === 'BUTTON' && n.textContent === '存为预设',
  )[0];
  assert.ok(nameInput && saveBtn);

  // Adding a 3rd distinct preset when custom_presets_max=2 is blocked with the localized message.
  nameInput.value = 'PresetThree';
  saveBtn.click();
  assert.deepEqual(Object.keys(NekoMaterials.snapshot().custom_presets).sort(), ['PresetOne', 'PresetTwo']);
  assert.equal(toasts.at(-1).msg, 'Custom preset limit reached (2)');
  assert.equal(toasts.at(-1).kind, 'warn');

  // Overwriting an existing preset at the cap is still allowed.
  nameInput.value = 'PresetOne';
  saveBtn.click();
  assert.deepEqual(Object.keys(NekoMaterials.snapshot().custom_presets).sort(), ['PresetOne', 'PresetTwo']);
  assert.equal(NekoMaterials.snapshot().custom_presets.PresetOne.global.blur, 22);
});

test('applyTheme preserves local material preset draft and dirty state when backend rejects preset overflow', async () => {
  const initial = makeBaseMaterials(22, { PresetOne: makePresetSpecParams(18) });
  const harness = createStudioHarness(initial);
  mountPanelDomStubs(harness);
  await harness.bootMaterials();
  const { NekoMaterials, __ntsPanel } = harness.window;
  const basePalette = {
    name: 'RaceCheck',
    enabled: true,
    vars: { '--nts-accent': '#112233' },
    dark_vars: {},
    materials: JSON.parse(JSON.stringify(initial)),
    updated_at: '2026-11-30T07:45:00Z',
  };
  __ntsPanel.state.palette = JSON.parse(JSON.stringify(basePalette));
  __ntsPanel.renderMeta({ discard: true });
  NekoMaterials.sync(basePalette);

  // Add a new local preset draft (simulating Panel B adding its 50th preset before Panel A commits).
  const nav = harness.document.getElementById('mt-tabs');
  nav.children.find((b) => b.textContent === '预设与画质').click();
  const pane = harness.document.getElementById('mt-pane');
  const nameInput = harness.document.getElementById('mt-preset-name');
  const saveBtn = harness.findDescendants(
    pane,
    (n) => n.tagName === 'BUTTON' && n.textContent === '存为预设',
  )[0];
  nameInput.value = 'PanelB-50';
  saveBtn.click();
  assert.equal(NekoMaterials.isDirty(), true);
  assert.ok(NekoMaterials.snapshot().custom_presets['PanelB-50']);

  // Backend rejects apply_theme with preset limit error -> panel must NOT reload/wipe the draft.
  let getThemeCalls = 0;
  harness.setFetchHandler((url) => {
    if (String(url).endsWith('/run/apply_theme')) {
      return Promise.resolve({
        ok: true,
        status: 200,
        async json() { return { ok: false, error: 'Custom preset limit reached (at most 50)' }; },
      });
    }
    if (String(url).endsWith('/run/get_theme')) {
      getThemeCalls += 1;
    }
    return Promise.resolve({ ok: true, status: 200, async json() { return { ok: true, result: {} }; } });
  });

  await __ntsPanel.applyTheme();
  assert.equal(getThemeCalls, 0);
  assert.equal(NekoMaterials.isDirty(), true);
  assert.ok(NekoMaterials.snapshot().custom_presets['PanelB-50']);
});

test('NekoMaterials.refreshTexts rebuilds mounted controls with late locale bundle while preserving drafts', async () => {
  const initial = makeBaseMaterials(22);
  const harness = createStudioHarness(initial);
  await harness.bootMaterials();
  const { NekoMaterials } = harness.window;
  NekoMaterials.sync({ enabled: true, materials: JSON.parse(JSON.stringify(initial)) });

  // Edit blur locally before the locale bundle finishes loading.
  const navBefore = harness.document.getElementById('mt-tabs');
  navBefore.children.find((b) => b.textContent === '基础材质').click();
  const blurInput = harness.findDescendants(
    harness.document.getElementById('mt-pane'),
    (n) => n.tagName === 'INPUT' && n.getAttribute('type') === 'range',
  )[0];
  assert.ok(blurInput, 'expected blur range input');
  blurInput.value = '31';
  blurInput.dispatchEvent({ type: 'input' });
  assert.equal(NekoMaterials.isDirty(), true);
  assert.equal(NekoMaterials.snapshot().global.blur, 31);

  // Simulate late i18n arrival (after whenI18nReady timed out and materials already mounted).
  const dict = {
    'themeStudio.materials.head.title': '高度なマテリアル',
    'themeStudio.materials.nav.base': '基本マテリアル',
    'themeStudio.materials.quality.balanced': 'バランス',
    'themeStudio.materials.param.blur.label': 'ぼかし半径',
  };
  harness.window.i18n = { isInitialized: true };
  harness.window.t = (key) => dict[key] || key;

  NekoMaterials.refreshTexts();

  const root = harness.document.getElementById('materials-root');
  const titleEl = harness.findDescendants(root, (n) => n.className === 'mt-head-title')[0];
  assert.ok(titleEl && titleEl.textContent.includes('高度なマテリアル'), 'expected rebuilt header title');
  const qualitySel = harness.document.getElementById('mt-quality');
  assert.ok(
    qualitySel.children.some((opt) => (opt.getAttribute('value') || opt.value) === 'balanced' && opt.textContent === 'バランス'),
    'expected rebuilt quality option label',
  );
  const navAfter = harness.document.getElementById('mt-tabs');
  assert.ok(
    navAfter.children.some((btn) => btn.textContent === '基本マテリアル'),
    'expected rebuilt section tab label',
  );
  const paneAfter = harness.document.getElementById('mt-pane');
  assert.ok(
    harness.findDescendants(paneAfter, (n) => n.textContent === 'ぼかし半径').length > 0,
    'expected rebuilt param label',
  );

  // Draft values and dirty state survive the rebuild.
  assert.equal(NekoMaterials.isDirty(), true);
  assert.equal(NekoMaterials.snapshot().global.blur, 31);
});
