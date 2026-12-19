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
import { scriptResourceEvents } from '../test/script-resource-events.cjs';
import { APP_SHELL_ENTRIES, REPO_ROOT } from './build.mjs';

const SHELL = 'frontend/app-shell/';
const DIST = 'static/dist/app-shell/';
const PREVIEW = 'static/minimized-chat-message-preview.html';
const staticPreviews = new Map([
  [PREVIEW, DIST + 'init.js'],
  ['static/social-hub-preview.html', 'static/social-hub-preview.js'],
  ['static/tutorial/visual/petal-transition-preview.html', 'static/tutorial/visual/petal-transition-preview.js'],
]);

// Count direct template tags. Shared Jinja includes are covered separately by
// test_app_shell_ratchet.py. Each main page arms its scheduler exactly once.
const hostLimits = new Map([
  ['templates/index.html', { external: 149, inline: 8, plan: 'pet-all' }],
  ['templates/chat.html', { external: 43, inline: 3, plan: 'chat-all' }],
]);
const globalProviders = new Map([
  ['appState', 'app-state'], ['appConst', 'app-state'], ['appUtils', 'app-state'],
  ['nekoCrossWindowBus', 'cross-window-bus'], ['YuiGuideCommon', '@guide'],
  ['_createNekoIdleDragSampleSession', 'avatar-ui-buttons-base'],
  ['_recordNekoIdleDragSample', 'avatar-ui-buttons-base'],
  ['_getNekoIdleDragReleaseVelocity', 'avatar-ui-buttons-base'],
]);
const VM_OPTIONS = { timeout: 3000, displayErrors: false };
const REGISTRY = '__NEKO_APP_SHELL__';
const anchors = new Map([
  ['static/debug-health.js', '@debug-health'],
  ['static/react/neko-chat/neko-chat-window.iife.js', '@react'],
  ['static/tutorial/yui-guide/common.js', '@guide'],
  ['static/js/theater_transport.js', '@theater'],
  ['static/js/microphone-input.js', '@microphone'],
  ['static/visit/native-cat-bridge.js', '@visit-bridge'],
  ['static/visit/cat-world.js', '@visit-world'],
  ['static/theater/curtain/loader.js', '@curtain'],
]);

// #4990 order, normalized to init calls. Script grouping is intentionally free.
// The React host, guide and theater runtimes must stay between their consumers.
const early = ['app-readonly-lock', 'app-terminal-control', 'session-control-store'];
const start = '@debug-health @terminal-boot ' + early.join(' ');
const transport = 'cross-window-bus cross-window-chat-mirror app-recommendations';
const state = 'app-state app-cat-mind app-cat-mind-debug';
const messages = 'ui app-chat-text-utils app-music-dispatch app-chat-avatar-image app-chat-avatar-state app-chat-avatar-editor app-chat-avatar';
const adapter = 'app-chat-adapter app-reply-tail';
const capture = 'app-widget-interaction app-spatial-audio @microphone app-voice-readiness app-audio-capture app-capture-mask app-screen';
const handoff = 'app-crop @guide interpage app-proactive app-settings';
const plugin = 'app-plugin-views app-agent app-character';
const socket = 'websocket game-route-sync app-telemetry app-buttons';
const surface = 'chat-host-core @react chat-host-surface chat-host-features';
const finish = 'visit-persona-panel chat-host-api @theater @curtain app-theater-runtime app-chat-export app-chat-sync app-character-profile-sync';

export const pageOrder = {
  'templates/index.html': `${start} @pet-shell app-storage-location desktop-capture-provider app-settings-store app-settings-desktop-keys
    cat-resource-registry avatar-ui-buttons-home-extras avatar-ui-buttons-base app-nekopower-ask ${transport}
    ${state} app-desktop-window-sensing avatar-ui-buttons-desktop-window ${messages} ${adapter}
    app-audio-playback app-muted-lipsync ${capture} app-activity-signal ${handoff} ${plugin} ${socket}
    app-game-voice-control app-prompt-shared app-autostart-provider app-context-prompt app-autostart-prompt
    app ${surface} @visit-bridge @visit-world ${finish} @guide-core app-auto-goodbye app-widget-mode`,
  'templates/chat.html': `${start} @chat-shell ${transport} desktop-capture-provider app-settings-store app-prompt-shared
    ${state} ${messages} app-audio-playback ${capture} ${handoff} app-nekopower-ask ${plugin} ${adapter}
    ${socket} app cat-resource-registry ${surface} ${finish}`,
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

function checkPreview(page, html, fragment, scripts, base) {
  const entry = staticPreviews.get(page);
  assert.ok(!html.includes('{{') && !html.includes('{%'), `${page}: preview must be static`);
  const policy = fragment.querySelector('meta[http-equiv="Content-Security-Policy" i]');
  assert.ok(policy && policy.parentElement === fragment.head && fragment.querySelector('meta[http-equiv="Content-Security-Policy" i], script') === policy,
    `${page}: preview CSP must precede scripts`);
  const directives = policy.content.split(';').map(s => s.trim().replace(/\s+/g, ' '));
  assert.deepEqual(directives.filter(s => /^script-src\b/i.test(s)), ["script-src 'self'"], `${page}: preview script CSP`);
  for (const tag of fragment.querySelectorAll('*')) {
    assert.ok(!tag.getAttributeNames().some(attr => /^on/i.test(attr)), `${page}: inline event handler`);
  }
  for (const tag of scripts) {
    const src = tag.getAttribute('src');
    assert.ok(!tag.matches('[async],[defer],[nomodule]') && /^(?:text\/javascript|application\/javascript|)$/i.test(tag.type),
      `${page}: preview scripts must load synchronously`);
    assert.ok(src && new URL(src, base).origin === new URL(base).origin && !tag.textContent.trim(),
      `${page}: preview requires external scripts from self`);
  }
  const last = scripts.at(-1);
  assert.ok(last && new URL(last.getAttribute('src'), base).pathname === '/' + entry,
    `${page}: missing preview entry ${entry}`);
}

function isSynchronous(tag) {
  return !tag.matches('[async],[defer],[nomodule]') && /^(?:text\/javascript|application\/javascript|)$/i.test(tag.type);
}

function hostSlots(page, scripts, plans, base) {
  const limit = hostLimits.get(page);
  if (!limit) return null;
  const external = scripts.filter(tag => tag.hasAttribute('src'));
  const activators = scripts.filter(tag => tag.hasAttribute('data-init-domain'));
  assert.ok(external.length <= limit.external, `${page}: external script count exceeds ${limit.external}`);
  assert.ok(scripts.length - external.length <= limit.inline, `${page}: inline script count exceeds ${limit.inline}`);
  assert.equal(activators.length, 1, `${page}: activation count`);
  const [start] = activators;
  assert.equal(start.dataset.initDomain, limit.plan, `${page}: wrong startup plan`);
  const plan = plans?.[limit.plan];
  assert.ok(Array.isArray(plan) && plan.length > 1 && plan[0]?.after === null, `${page}: missing initial phase`);
  const slots = new Map();
  let previous = -1;
  for (const [index, { after, domains }] of plan.entries()) {
    assert.ok(Array.isArray(domains) && domains.length && domains.every(name =>
      typeof name === 'string' && name && name.trim() === name), `${page}: empty init`);
    let tag = start;
    if (index) {
      assert.ok(typeof after === 'string' && after.startsWith('/static/') && new URL(after, base).pathname === after,
        `${page}: invalid dependency path ${after}`);
      const matches = external.filter(script => {
        const url = new URL(script.getAttribute('src'), base);
        return url.origin === base.origin && url.pathname === after;
      });
      assert.equal(matches.length, 1, `${page}: missing or duplicate script ${after}`);
      tag = matches[0];
      assert.ok(tag.hasAttribute('data-shell-dependency'), `${page}: unmarked dependency ${after}`);
    }
    assert.ok(isSynchronous(tag), `${page}: must load synchronously ${after || 'init.js'}`);
    const position = scripts.indexOf(tag);
    assert.ok(position > previous, `${page}: dependency order ${after}`);
    previous = position;
    slots.set(tag, domains);
  }
  for (const tag of scripts) {
    // document.write can create a second parser-blocking script with the same
    // trusted resource event. The parsed template only exposes the original tag.
    if (!tag.hasAttribute('src') && isSynchronous(tag)) {
      assert.doesNotMatch(tag.textContent, /<script(?=\s)[^<>]*\sdata-shell-dependency(?=[\s=>])/i,
        `${page}: inline dependency marker must stay on its static script`);
    }
    if (tag.hasAttribute('data-shell-dependency')) {
      assert.ok(tag !== start && slots.has(tag), `${page}: unexpected dependency marker ${tag.src}`);
    }
  }
  return slots;
}

function checkPage(page, html, bundles, used, initialized, domains, plans) {
  const source = html.replace(/\{#[\s\S]*?#\}/g, '')
    .replace(/\{\{\s*static_asset_version\s*\}\}/g, 'static-build')
    .replace(/\{\{\s*react_chat_asset_version\s*\}\}/g, 'react-build');
  const base = new URL('https://local.invalid/' + (page.startsWith('static/') ? page : ''));
  // Keep real tag URLs for host events. Fragment parsing also drops head/body
  // elements and would hide an inline body.onload in a preview.
  const dom = hostLimits.has(page) || staticPreviews.has(page) ? new JSDOM(source, { url: base.href }) : null;
  const fragment = dom?.window.document ?? JSDOM.fragment(source);
  const scripts = Array.from(fragment.querySelectorAll('script'));
  const expected = pageOrder[page]?.split(/\s+/) ?? [];
  const available = new Set();
  const loaded = new Set();
  const order = [];
  const errors = [];
  const resources = hostLimits.has(page) ? scriptResourceEvents(dom.window.document) : null;
  const host = { document: resources?.document ?? dom?.window.document ?? {}, URL };
  Object.defineProperty(host.document, 'currentScript', { writable: true, value: null });
  host.window = host;
  const context = createContext(host);
  dom?.window.addEventListener('error', event => {
    if (event.error) {
      event.preventDefault();
      errors.push(event.error);
    }
  });

  // Keep one registry throughout a page. Only intercept domain execution,
  // leaving registrations and the built scheduler's captured events intact.
  function observeRegistry() {
    const registry = host[REGISTRY];
    host[REGISTRY] = { ...registry, initDomain(name) {
      assert.ok(registry.hasDomain(name), `${page}: ${name} not registered before init`);
      assert.ok(!order.includes(name), `${page}: duplicate init ${name}`);
      for (const global of domains[name].requiresGlobals) {
        const provider = globalProviders.get(global);
        assert.ok(provider && order.includes(provider), `${page}: ${name} needs ${global} before activation`);
      }
      order.push(name);
      initialized.add(name);
      return true;
    } };
  }
  function observe(names, run) {
    const before = order.length;
    run();
    if (errors.length) throw errors[0];
    assert.deepEqual(order.slice(before), names, `${page}: init.js dispatch ${names.join(', ')}`);
  }

  function runScript(tag, src, slots) {
    const url = tag.getAttribute('src') ?? '';
    const anchor = anchors.get(src);
    if (anchor && expected.includes(anchor)) order.push(anchor);
    else if (!src.startsWith(DIST) && !tag.hasAttribute('data-init-domain')) return;
    assert.ok(isSynchronous(tag), `${page}: must load synchronously ${url}`);
    if (anchor) {
      assert.ok(!tag.hasAttribute('data-init-domain'), `${page}: expected init.js`);
      return;
    }
    const bundle = bundles.get(src);
    assert.ok(bundle && url.startsWith('/' + DIST), `${page}: unknown entry ${url}`);
    used.add(src);
    const requested = tag.getAttribute('data-init-domain');
    if (bundle.id === 'init') {
      const names = slots ? slots.get(tag) : requested?.split(',').map(s => s.trim());
      assert.ok(names?.every(Boolean), `${page}: empty init`);
      assert.ok(host[REGISTRY], `${page}: not registered before init`);
      observe(names, () => bundle.script.runInContext(context, VM_OPTIONS));
      return;
    }
    assert.equal(requested, null, `${page}: expected init.js for ${requested}`);
    assert.ok(!loaded.has(src), `${page}: duplicate script ${src}`);
    loaded.add(src);
    const registry = host[REGISTRY];
    bundle.script.runInContext(context, VM_OPTIONS);
    if (registry) assert.equal(host[REGISTRY], registry, `${page}: registry replaced by ${src}`);
    else if (host[REGISTRY]) observeRegistry();
    if (['guide-core', 'terminal-boot', 'pet-shell', 'chat-shell'].includes(bundle.id)) order.push('@' + bundle.id);
    for (const name of bundle.names) {
      assert.ok(!available.has(name), `${page}: duplicate provider for ${name}`);
      available.add(name);
    }
    if (available.size) {
      assert.deepEqual(new Set(host[REGISTRY].listRegisteredDomains()), available, `${page}: registrations after ${src}`);
    }
  }

  try {
    if (page === PREVIEW) assert.equal(scripts.length, 2, `${page}: standalone CSP preview`);
    if (staticPreviews.has(page)) checkPreview(page, html, fragment, scripts, base);
    const slots = hostSlots(page, scripts, plans, base);
    for (const tag of scripts) {
      const url = tag.getAttribute('src') ?? '';
      const src = decodeURIComponent(new URL(url, base).pathname).slice(1);
      assert.ok(!/^static\/app(?:\/|$)/i.test(src) && !/url_for\([^)]*['"]\/?app\//.test(url), `${page}: classic script ${url}`);
      // The page defines this independently after init.js and before React.
      if (slots && !url && /window\.__NEKO_REACT_CHAT_ASSET_VERSION__\s*=\s*\{\{\s*react_chat_asset_version\s*\|\s*tojson\s*\}\}/.test(tag.textContent)) {
        host.__NEKO_REACT_CHAT_ASSET_VERSION__ = 'react-build';
      }
      host.document.currentScript = tag;
      runScript(tag, src, slots);
      host.document.currentScript = null;
      if (!slots || !url) continue;
      const dependency = tag.hasAttribute('data-shell-dependency');
      if (dependency) {
        const react = src === 'static/react/neko-chat/neko-chat-window.iife.js';
        if (react) {
          assert.equal(host.__NEKO_REACT_CHAT_ASSET_VERSION__, 'react-build', page + ': missing React version');
        }
        // Page-dispatched events must not consume the real resource's slot.
        for (const type of ['load', 'error']) {
          observe([], () => tag.dispatchEvent(new dom.window.Event(type)));
        }
        for (const mismatch of react ? ['unmarked', 'version'] : ['unmarked', 'version', 'query']) {
          const copy = tag.cloneNode();
          if (mismatch === 'unmarked') copy.removeAttribute('data-shell-dependency');
          else if (mismatch === 'query') copy.src = tag.src + '&duplicate=1';
          else copy.src = '/' + src + '?v=different';
          tag.after(copy);
          observe([], () => resources.complete(copy));
          copy.remove();
        }
      }
      observe(dependency ? slots.get(tag) : [], () => resources.complete(tag));
    }
    if (slots) observe([], () => host.document.dispatchEvent(new dom.window.Event('DOMContentLoaded')));
    assert.deepEqual(order, expected, `${page}: domain order`);
    // Small avatar entries can optionally register the shared resource registry.
    if (available.has('avatar-ui-buttons-base') && !expected.includes('cat-resource-registry')) {
      available.delete('cat-resource-registry');
    }
    assert.deepEqual(available, new Set(expected.filter(name => !name.startsWith('@'))), `${page}: wrong bundle`);
  } finally {
    dom?.window.close();
  }
}

// Cover classic scripts, templates and workspace sources, including files that
// don't currently appear in a bundle. Tests intentionally name the old globals.
function checkBrowserSources(root, read, pages, dir) {
  for (const item of fs.readdirSync(path.join(root, dir), { withFileTypes: true })) {
    const file = dir + '/' + item.name;
    if (item.isDirectory()) {
      if (!['node_modules', 'dist', 'coverage', '__tests__'].includes(item.name)) {
        checkBrowserSources(root, read, pages, file);
      }
    } else if (item.isFile() && !/\.(?:test|spec)\./i.test(item.name)) {
      if (/\.html?$/i.test(item.name)) pages.add(file);
      if (!/\.(?:html?|[cm]?[jt]sx?|vue)$/i.test(item.name)) continue;
      const code = read(file);
      assert.ok(!/\b__app\w*Parts\b/.test(code), `${file}: legacy app Parts global`);
      assert.ok(!/(?:\.src\s*=|\.setAttribute\(\s*['"]src['"]\s*,)\s*['"`]\/static\/app\//i.test(code),
        `${file}: dynamic classic script`);
    }
  }
}

export async function checkEntrypoints(root = REPO_ROOT, entries = APP_SHELL_ENTRIES) {
  assert.ok(!fs.existsSync(path.join(root, 'static/app')), 'physical static/app has returned');
  const read = file => fs.readFileSync(path.join(root, file), 'utf8');
  const { files, domains, hostPlans } = JSON.parse(read(SHELL + 'domain-sources.json'));
  checkFiles(root, files);
  checkRoutes(read);
  const bundles = await checkBundles(root, read, entries, domains);
  const used = new Set();
  const initialized = new Set();
  const pages = new Set([...Object.keys(pageOrder), ...staticPreviews.keys()]);
  for (const entry of staticPreviews.values()) assert.ok(read(entry).trim(), `empty preview script ${entry}`);
  for (const dir of ['templates', 'static', 'frontend']) checkBrowserSources(root, read, pages, dir);
  for (const page of pages) checkPage(page, read(page), bundles, used, initialized, domains, hostPlans);
  assert.deepEqual(used, new Set(bundles.keys()), 'unused HTML bundles');
  assert.deepEqual(initialized, new Set(Object.keys(domains)), 'domains never initialized');
  return `[app-shell] checked ${pages.size} pages, ${entries.length} entries and ${initialized.size} domains`;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  console.log(await checkEntrypoints());
}
