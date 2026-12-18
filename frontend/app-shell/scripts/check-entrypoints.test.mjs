import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import ts from 'typescript';
import { PACKAGE_ROOT, REPO_ROOT } from './build.mjs';
import { checkEntrypoints, flatPaths, pageOrder } from './check-entrypoints.mjs';

const dist = 'static/dist/app-shell/';
const manifest = 'frontend/app-shell/domain-sources.json';
const router = 'main_routers/pages_router.py';
const aliases = 'utils/static_assets.py';
const chat = 'templates/chat.html';
const init = `${dist}init.js`;
const read = file => fs.readFileSync(file, 'utf8');

function transpile(file) {
  return ts.transpileModule(read(path.join(PACKAGE_ROOT, 'src', file)), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
}

// Synthetic build, real registry and scheduler. No pre-built dist or git history.
function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-entry-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const write = (file, text) => {
    fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
    fs.writeFileSync(path.join(root, file), text);
  };
  const files = {};
  const domains = {};
  const entries = [];
  const add = (id, code, fileName = `neko-${id}.iife.js`, format = 'iife') => {
    const entry = `src/entries/${id}.ts`;
    entries.push({ id, entry, fileName, format });
    write('frontend/app-shell/' + entry, code);
    write(dist + fileName, code);
    return dist + fileName;
  };
  for (const legacy of flatPaths()) {
    const name = path.parse(legacy).name;
    files[legacy] = `frontend/app-shell/src/${name === 'app-websocket' ? 'websocket/index' : name}.ts`;
    write(files[legacy], 'export function init() {}');
  }
  write(router, read(path.join(REPO_ROOT, router)));
  write(aliases, `LEGACY_APP_SHELL_ALIASES = {
    "app/app-crop.js": "dist/app-shell/neko-crop-overlay.iife.js",
    "app/app-screen-inspection.js": "dist/app-shell/neko-screen-inspection.js",
  }`);
  add('crop-overlay', 'window.appCrop = { cropImage(){}, cancel(){} }');
  add('screen-inspection', 'export function handleScreenInspection() {}', 'neko-screen-inspection.js', 'es');
  add('init', transpile('entries/init.ts'), 'init.js');
  const registry = transpile('runtime-registry.ts');
  const early = ['app-readonly-lock', 'app-terminal-control', 'session-control-store'];
  const provider = (id, names) => {
    const bundle = add(id, `(() => {
      const exports = {};
      ${registry}
      const r = exports.ensureAppShellRegistry();
      for (const name of ${JSON.stringify(names)}) r.registerDomain(name, { init() {} });
      const version = '?v=fixture';
      window.lazy = () => import("/static/dist/app-shell/neko-screen-inspection.js" + version);
    })()`);
    for (const name of names) {
      domains[name] ??= { bundle, bundles: [], initScript: init, requiresGlobals: [] };
      domains[name].bundles.push(bundle);
    }
    return bundle;
  };
  const markers = {
    '@debug-health': 'static/debug-health.js',
    '@terminal-boot': provider('terminal-boot', early),
    '@guide-core': add('guide-core', 'window.NekoGuideCore = { GUIDE_EVENTS: {} }'),
    '@guide': 'static/tutorial/yui-guide/common.js',
    '@react': 'static/react/neko-chat/neko-chat-window.iife.js',
    '@theater': 'static/js/theater_transport.js',
  };
  const script = (src, attr = '') => `<script src="/${src}?v={{ version }}"${attr}></script>`;
  for (const [page, text] of Object.entries(pageOrder)) {
    const order = text.split(/\s+/);
    const names = order.filter(name => !name.startsWith('@') && !early.includes(name));
    let html = '<!-- <script src="/static/app/app.js"></script> -->';
    if (names.length) {
      const host = order.find(name => name === '@pet-shell' || name === '@chat-shell');
      if (host) markers[host] = provider(host.slice(1), names);
      else html += script(provider(path.parse(page).name, names));
    }
    while (order.length) {
      if (markers[order[0]]) html += script(markers[order.shift()]);
      else {
        const group = [];
        while (order.length && !markers[order[0]]) group.push(order.shift());
        html += script(init, ` data-init-domain="${group.join(', ')}"`);
      }
    }
    write(page, html);
  }
  write(manifest, JSON.stringify({ files, domains }));
  return { root, entries, write };
}

test('app-shell entry guard accepts grouped slots, independent hosts, lazy ES and native aliases', async t => {
  const { root, entries, write } = fixture(t);
  const check = () => checkEntrypoints(root, entries);
  await check();

  const cases = [
    ['flat JS fallback', manifest, s => s.replace('/app-state.ts', '/app-state.js'), /TypeScript implementation/],
    ['classic src', chat, s => s + '<script src="/static/app/app-new.js?v=2"></script>', /classic script/],
    ['unlisted subpage', 'templates/new.html', () => '<script src="/static/app/new/legacy.js"></script>', /classic script/],
    ['relative classic src', 'static/native.html', () => '<script src="app/app.js"></script>', /classic script/],
    ['wrong bundle', 'templates/card_maker.html', s => s.replace('neko-card_maker', 'neko-character_card_manager'), /wrong bundle/],
    ['empty slot', chat, s => s.replace('app-state,', 'app-state,,'), /empty init/],
    ['late provider', chat, s => s.replace(/(<script src="\/static\/dist.*?<\/script>)(<script .*?<\/script>)/, '$2$1'), /not registered/],
    ['host before terminal init', chat, s => s.replace(/(<script [^>]+data-init-domain="app-readonly-lock.*?<\/script>)(<script .*?chat-shell.*?<\/script>)/, '$2$1'), /domain order/],
    ['async host', chat, s => s.replace('src="/static/dist', 'defer src="/static/dist'), /synchronously/],
    ['duplicate init', chat, s => s.replace('app-state,', 'app-state, app-state,'), /duplicate init/],
    ['duplicate provider', chat, s => s + s, /duplicate script/],
    ['reordered', 'templates/drawing_guess.html', s => s.replace('app-state, app-audio-playback', 'app-audio-playback, app-state'), /domain order/],
    ['missing subpage', 'templates/character_card_manager.html', () => null, /character_card_manager/],
    ['lost settings', 'templates/settings_window.html', s => s.replace(', app-settings-window', ''), /domain order/],
    ['lost preview', 'static/minimized-chat-message-preview.html', () => '', /standalone CSP preview/],
    ['wrong full route', router, s => s.replace(/(["'])\/chat_full\1/, '"/chat_missing"'), /chat_full/],
    ['scheduler no-op', init, () => 'void 0;', /init.js dispatch/],
    ['one-shot scheduler', init, s => 'if (!window.once) { window.once = true; ' + s + ' }', /init.js dispatch/],
    ['replaced registry', dist + 'neko-chat-shell.iife.js',
      s => 'if (window.__NEKO_APP_SHELL__?.hasDomain("app-terminal-control")) delete window.__NEKO_APP_SHELL__; ' + s, /registry replaced/],
    ['stale alias', aliases, s => s.replace('neko-crop-overlay', 'old-crop'), /crop-overlay/],
    ['lost import', dist + 'neko-chat-shell.iife.js', s => s.replace('neko-screen-inspection', 'old'), /lazy screen inspection/],
    ['lost version', dist + 'neko-pet-shell.iife.js', s => s.replace(' + version', ''), /lazy screen inspection/],
    ['duplicate registration', dist + 'neko-pet-shell.iife.js', s => s + ';' + s, /duplicate registration/],
    ['stale manifest', manifest, s => s.replace('"requiresGlobals":[]', '"requiresGlobals":["missing"]'), /requiresGlobals/],
    ['stale provider list', manifest, s => {
      const data = JSON.parse(s);
      data.domains['app-state'].bundles.pop();
      return JSON.stringify(data);
    }, /app-state: bundles/],
    ['lost mapping', manifest, s => s.replace('static/app/app-chat-sync.js', 'static/app/app-fake.js'), /app-chat-sync/],
    ['missing source', 'frontend/app-shell/src/app-chat-sync.ts', () => null, /app-chat-sync/],
    ['lost artifact', dist + 'neko-chat-shell.iife.js', () => null, /build output/],
    ['legacy file', 'static/app/app-returned.js', () => '// old', /physical static/],
  ];
  for (const [label, file, change, failure] of cases) {
    await t.test(label, async () => {
      const target = path.join(root, file);
      const before = fs.existsSync(target) ? read(target) : null;
      const after = change(before);
      assert.notEqual(after, before);
      const newDirectory = !fs.existsSync(path.dirname(target));
      if (after === null) fs.unlinkSync(target);
      else write(file, after);
      try {
        await assert.rejects(check, failure);
      } finally {
        if (before === null) fs.unlinkSync(target);
        else write(file, before);
        if (newDirectory) fs.rmdirSync(path.dirname(target));
      }
    });
  }
});
