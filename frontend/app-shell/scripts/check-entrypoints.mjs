/**
 * Run after npm run build. Guard the hand-off between the Python routes, HTML
 * script slots, manifest and emitted code. Keep page order independent of the
 * manifest so deleting a slot and its metadata together still fails CI.
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createContext, Script } from 'node:vm';
import { JSDOM } from 'jsdom';
import { APP_SHELL_ENTRIES, REPO_ROOT } from './build.mjs';

const SHELL = 'frontend/app-shell/';
const DIST = 'static/dist/app-shell/';
const PREVIEW = 'static/minimized-chat-message-preview.html';
const VM_OPTIONS = { timeout: 3000, displayErrors: false };
const REGISTRY = '__NEKO_APP_SHELL__';
const anchors = new Map([
  ['static/debug-health.js', '@debug-health'],
  ['static/react/neko-chat/neko-chat-window.iife.js', '@react'],
  ['static/tutorial/yui-guide/common.js', '@guide'],
  ['static/js/theater_transport.js', '@theater'],
]);

// #4990 order, normalized to init calls. Script grouping is intentionally free.
// The React host, guide and theater runtimes must stay between their consumers.
const early = ['app-readonly-lock', 'app-terminal-control', 'session-control-store'];
const start = '@debug-health @terminal-boot ' + early.join(' ');
const transport = 'cross-window-bus cross-window-chat-mirror app-recommendations';
const state = 'app-state app-cat-mind app-cat-mind-debug';
const messages = 'ui app-chat-text-utils app-music-dispatch app-chat-avatar-image app-chat-avatar-state app-chat-avatar-editor app-chat-avatar';
const adapter = 'app-chat-adapter app-reply-tail';
const capture = 'app-widget-interaction app-spatial-audio app-voice-readiness app-audio-capture app-capture-mask app-screen';
const handoff = 'app-crop @guide interpage app-proactive app-settings';
const plugin = 'app-plugin-views app-agent app-character';
const socket = 'websocket game-route-sync app-telemetry app-buttons';
const surface = 'chat-host-core @react chat-host-surface chat-host-features visit-persona-panel chat-host-api @theater app-theater-runtime app-chat-export app-chat-sync app-character-profile-sync';

export const pageOrder = {
  'templates/index.html': `${start} @pet-shell app-storage-location desktop-capture-provider app-settings-store app-settings-desktop-keys
    cat-resource-registry avatar-ui-buttons-home-extras avatar-ui-buttons-base app-nekopower-ask ${transport}
    ${state} app-desktop-window-sensing avatar-ui-buttons-desktop-window ${messages} ${adapter}
    app-audio-playback app-muted-lipsync ${capture} app-activity-signal ${handoff} ${plugin} ${socket}
    app-game-voice-control app-prompt-shared app-autostart-provider app-context-prompt app-autostart-prompt
    app ${surface} @guide-core app-auto-goodbye app-widget-mode`,
  'templates/chat.html': `${start} @chat-shell ${transport} desktop-capture-provider app-settings-store app-prompt-shared
    ${state} ${messages} app-audio-playback ${capture} ${handoff} app-nekopower-ask ${plugin} ${adapter}
    ${socket} app cat-resource-registry ${surface}`,
  'templates/drawing_guess.html': 'app-state app-audio-playback avatar-ui-buttons-base',
  'templates/character_card_manager.html': 'avatar-ui-buttons-base app-character-profile-sync app-chat-sync',
  'templates/agenthud.html': 'app-nekopower-ask app-prompt-shared @react app-plugin-views',
  'templates/avatar_tool_editor.html': 'app-prompt-shared @react',
  'templates/settings_window.html': 'settings-window-theme app-settings-store app-settings-desktop-keys app-settings-shell-provider app-settings-window',
  'templates/memory_browser.html': 'app-storage-location @guide @guide-core app-prompt-shared',
  'templates/api_key_settings.html': '@guide @guide-core',
  'templates/theater.html': 'app-prompt-shared',
  'templates/visit_persona.html': 'app-prompt-shared visit-persona-panel',
  'templates/card_maker.html': 'avatar-ui-buttons-base',
  'templates/live2d_parameter_editor.html': 'avatar-ui-buttons-base',
  'templates/model_manager.html': 'avatar-ui-buttons-base',
  'templates/soccer_demo.html': 'avatar-ui-buttons-base',
  [PREVIEW]: 'minimized-message-view',
};

// Derive the flat inventory from the page contract; only the lazy ES entry is
// outside HTML. Older nested mappings aren't part of this count.
export function flatPaths() {
  const flat = new Set(['app-screen-inspection', 'app-websocket', 'session-control-store',
    'cross-window-bus', 'cross-window-chat-mirror', 'game-route-sync', 'desktop-capture-provider', 'visit-persona-panel']);
  for (const name of Object.values(pageOrder).join(' ').split(/\s+/)) {
    if (/^app(?:-|$)/.test(name)) flat.add(name);
  }
  assert.equal(flat.size, 58, '#4990 flat entry count');
  return Array.from(flat, name => `static/app/${name}.js`).sort();
}

function checkFiles(root, files) {
  const keys = Object.keys(files).filter(key => /^static\/app\/[^/]+$/.test(key));
  assert.deepEqual(keys.sort(), flatPaths());
  for (const key of keys) {
    const source = files[key];
    assert.match(source, /^frontend\/app-shell\/src\/[\w/-]+\.ts$/, key + ' must resolve to a TypeScript implementation');
    if (key.endsWith('/app-websocket.js')) assert.equal(source, SHELL + 'src/websocket/index.ts');
    else assert.equal(path.parse(source).name, path.parse(key).name, key);
    const stat = fs.statSync(path.join(root, source));
    assert.ok(stat.isFile() && stat.size > 0, `${key}: ${source}`);
  }
}

function checkRoutes(read) {
  const router = read('main_routers/pages_router.py');
  const handlers = new Map();
  for (const body of router.split(/^@router\./m)) {
    const route = body.match(/^get\(\s*["']([^"']+)["']/);
    if (route) handlers.set(route[1], body);
  }
  for (const [url, template, kind] of [
    ['/', 'index'], ['/chat', 'chat', 'compact'], ['/chat_full', 'chat', 'full'],
    ['/drawing_guess_demo', 'drawing_guess'], ['/settings_window', 'settings_window'],
    ['/character_card_manager', 'character_card_manager'],
  ]) {
    const body = handlers.get(url) ?? '';
    assert.match(body, new RegExp(`TemplateResponse\\(\\s*request,\\s*["']templates/${template}\\.html["']`), url);
    if (kind) {
      for (const field of ['initial_chat_surface_mode', 'initial_chat_host_kind']) {
        assert.match(body, new RegExp(`["']${field}["']\\s*:\\s*["']${kind}["']`), `${url} ${field}`);
      }
    }
  }
}

// Run each IIFE in a fresh bare window. A second observation records duplicate
// calls hidden by the production registry's idempotence, plus requiresGlobals.
function registryNames(script, src, domains) {
  const host = {};
  host.window = host;
  script.runInNewContext(host, VM_OPTIONS);
  const registry = host[REGISTRY];
  assert.ok(registry, `${src}: registry missing`);
  const names = Array.from(registry.listRegisteredDomains());
  assert.ok(names.length && !registry.listInitializedDomains().length, `${src}: registration must be synchronous and lazy`);
  const calls = [];
  const observer = {
    registerDomain(name, definition) {
      assert.ok(!calls.includes(name), `${src}: duplicate registration ${name}`);
      assert.ok(Object.hasOwn(domains, name), `${src}: unknown domain ${name}`);
      assert.equal(typeof definition.init, 'function', name);
      assert.deepEqual(Array.from(definition.requiresGlobals ?? []), domains[name].requiresGlobals, `${src}: ${name} requiresGlobals`);
      calls.push(name);
    },
    hasDomain: name => calls.includes(name),
    isDomainInitialized: () => false,
    initDomain: name => assert.fail(`${src}: eager init ${name}`),
  };
  script.runInNewContext({ window: { [REGISTRY]: observer } }, VM_OPTIONS);
  assert.deepEqual(calls, names, src);
  return names;
}

async function checkBundles(root, read, entries, domains) {
  const out = fs.readdirSync(path.join(root, DIST)).filter(name => name.endsWith('.js'));
  assert.deepEqual(out.sort(), entries.map(entry => entry.fileName).sort(), 'build output vs APP_SHELL_ENTRIES');
  const bundles = new Map();
  const ids = new Map();
  const aliases = read('utils/static_assets.py').match(/^LEGACY_APP_SHELL_ALIASES\b[^=]*=\s*\{([^}]*)\}/m)?.[1] ?? '';
  for (const { id, entry, fileName, format = 'iife' } of entries) {
    assert.ok(!ids.has(id), `duplicate entry ${id}`);
    const src = DIST + fileName;
    const code = read(src);
    assert.ok(code.trim() && fs.existsSync(path.join(root, SHELL, entry)), `${entry} -> ${src}`);
    ids.set(id, src);
    if (id === 'screen-inspection') {
      assert.equal(format, 'es', id);
      const module = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
      assert.equal(typeof module.handleScreenInspection, 'function', src);
      continue;
    }
    assert.equal(format, 'iife', id);
    const script = new Script(code, { filename: src });
    if (id === 'crop-overlay' || id === 'guide-core') {
      const host = {};
      host.window = host;
      script.runInNewContext(host, VM_OPTIONS);
      assert.equal(host[REGISTRY], undefined, src);
      if (id === 'crop-overlay') {
        assert.equal(typeof host.appCrop?.cropImage, 'function', src);
        assert.equal(typeof host.appCrop?.cancel, 'function', src);
        continue;
      }
      assert.ok(host.NekoGuideCore?.GUIDE_EVENTS, src);
    }
    const names = ['init', 'guide-core'].includes(id) ? [] : registryNames(script, src, domains);
    if (id === 'terminal-boot') assert.deepEqual(new Set(names), new Set(early), id);
    bundles.set(src, { id, names, script });
  }
  assert.equal(ids.get('init'), DIST + 'init.js');
  for (const [name, meta] of Object.entries(domains)) {
    const actual = [...bundles.keys()].filter(src => bundles.get(src).names.includes(name));
    assert.ok(actual.includes(meta.bundle), `${name}: missing from ${meta.bundle}`);
    assert.deepEqual(actual.sort(), [...(meta.bundles ?? [meta.bundle])].sort(), `${name}: bundles`);
    assert.equal(meta.initScript, ids.get('init'), `${name}: initScript`);
  }
  for (const [old, id] of [['app-crop', 'crop-overlay'], ['app-screen-inspection', 'screen-inspection']]) {
    const target = ids.get(id)?.slice('static/'.length);
    assert.ok(target, `missing ${id} entry`);
    assert.match(aliases, new RegExp(`^\\s*["']app/${old}\\.js["']\\s*:\\s*["']${target.replaceAll('.', '\\.')}["']`, 'm'), id);
  }
  for (const id of ['pet-shell', 'chat-shell']) {
    const code = read(ids.get(id));
    const target = ids.get('screen-inspection').replaceAll('.', '\\.');
    // The path stays literal. The suffix carries only the activation script's version.
    assert.ok(new RegExp(`\\bimport\\s*\\(\\s*["']/${target}["']\\s*\\+\\s*[$\\w]+\\s*\\)`).test(code), `${id}: lazy screen inspection import`);
  }
  return bundles;
}

function checkPage(page, html, bundles, used, initialized) {
  const fragment = JSDOM.fragment(html.replace(/\{#[\s\S]*?#\}/g, ''));
  const scripts = Array.from(fragment.querySelectorAll('script'));
  const base = 'https://local.invalid/' + (page.startsWith('static/') ? page : '');
  const expected = pageOrder[page]?.split(/\s+/) ?? [];
  const available = new Set();
  const loaded = new Set();
  const order = [];
  // A single window per page exposes one-shot schedulers and bundles that
  // accidentally replace a registry installed by an earlier script.
  const host = { document: {} };
  host.window = host;
  const context = createContext(host);
  if (page === PREVIEW) assert.equal(scripts.length, 2, `${page}: standalone CSP preview`);

  for (const tag of scripts) {
    const url = tag.getAttribute('src') ?? '';
    const src = decodeURIComponent(new URL(url, base).pathname).slice(1);
    assert.ok(!/^static\/app(?:\/|$)/i.test(src) && !/url_for\([^)]*['"]\/?app\//.test(url), `${page}: classic script ${url}`);
    const anchor = anchors.get(src);
    if (anchor && expected.includes(anchor)) order.push(anchor);
    else if (!src.startsWith(DIST) && !tag.hasAttribute('data-init-domain')) continue;
    assert.ok(!tag.matches('[async],[defer],[nomodule]') && /^(?:text\/javascript|application\/javascript|)$/i.test(tag.type),
      `${page}: must load synchronously ${url}`);
    if (anchor) {
      assert.ok(!tag.hasAttribute('data-init-domain'), `${page}: expected init.js`);
      continue;
    }
    const bundle = bundles.get(src);
    assert.ok(bundle && url.startsWith('/' + DIST), `${page}: unknown entry ${url}`);
    used.add(src);
    host.document.currentScript = tag;
    const registry = host[REGISTRY];
    const requested = tag.getAttribute('data-init-domain');
    if (bundle.id !== 'init') {
      assert.equal(requested, null, `${page}: expected init.js for ${requested}`);
      assert.ok(!loaded.has(src), `${page}: duplicate script ${src}`);
      loaded.add(src);
      bundle.script.runInContext(context, VM_OPTIONS);
      if (registry) assert.equal(host[REGISTRY], registry, `${page}: registry replaced by ${src}`);
      if (['guide-core', 'terminal-boot', 'pet-shell', 'chat-shell'].includes(bundle.id)) order.push('@' + bundle.id);
      for (const name of bundle.names) {
        assert.ok(!available.has(name), `${page}: duplicate provider for ${name}`);
        available.add(name);
      }
      if (available.size) {
        assert.deepEqual(new Set(host[REGISTRY].listRegisteredDomains()), available, `${page}: registrations after ${src}`);
      }
      continue;
    }

    // Use the built scheduler with document.currentScript. Observe dispatch,
    // without starting audio, websocket or any browser-dependent feature.
    const names = requested?.split(',').map(s => s.trim());
    assert.ok(names?.every(Boolean), `${page}: empty init`);
    const calls = [];
    host[REGISTRY] = { ...registry, initDomain(name) {
      assert.ok(registry?.hasDomain(name), `${page}: ${name} not registered before init`);
      assert.ok(!order.includes(name), `${page}: duplicate init ${name}`);
      order.push(name);
      calls.push(name);
      initialized.add(name);
      return true;
    } };
    bundle.script.runInContext(context, VM_OPTIONS);
    host[REGISTRY] = registry;
    assert.deepEqual(calls, names, `${page}: init.js dispatch ${requested}`);
  }
  assert.deepEqual(order, expected, `${page}: domain order`);
  // The small avatar entry also registers the optional shared resource registry.
  if (available.has('avatar-ui-buttons-base') && !expected.includes('cat-resource-registry')) {
    available.delete('cat-resource-registry');
  }
  assert.deepEqual(available, new Set(expected.filter(name => !name.startsWith('@'))), `${page}: wrong bundle`);
}

export async function checkEntrypoints(root = REPO_ROOT, entries = APP_SHELL_ENTRIES) {
  assert.ok(!fs.existsSync(path.join(root, 'static/app')), 'physical static/app has returned');
  const read = file => fs.readFileSync(path.join(root, file), 'utf8');
  const { files, domains } = JSON.parse(read(SHELL + 'domain-sources.json'));
  checkFiles(root, files);
  checkRoutes(read);
  const bundles = await checkBundles(root, read, entries, domains);
  const used = new Set();
  const initialized = new Set();
  const pages = new Set(Object.keys(pageOrder));
  for (const dir of ['templates', 'static']) {
    for (const file of fs.readdirSync(path.join(root, dir), { recursive: true })) {
      if (/\.html?$/i.test(file)) pages.add(dir + '/' + file.replaceAll('\\', '/'));
    }
  }
  for (const page of pages) checkPage(page, read(page), bundles, used, initialized);
  assert.deepEqual(used, new Set(bundles.keys()), 'unused HTML bundles');
  assert.deepEqual(initialized, new Set(Object.keys(domains)), 'domains never initialized');
  return `[app-shell] checked ${pages.size} pages, ${entries.length} entries and ${initialized.size} domains`;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  console.log(await checkEntrypoints());
}
