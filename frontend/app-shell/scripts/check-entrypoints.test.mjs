import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { Script } from 'node:vm';
import { JSDOM, ResourceLoader, VirtualConsole } from 'jsdom';
import ts from 'typescript';
import { PACKAGE_ROOT, REPO_ROOT } from './build.mjs';
import { checkEntrypoints, flatPaths, pageOrder } from './check-entrypoints.mjs';

const dist = 'static/dist/app-shell/';
const manifest = 'frontend/app-shell/domain-sources.json';
const router = 'main_routers/pages_router.py';
const aliases = 'utils/static_assets.py';
const chat = 'templates/chat.html';
const socialPreview = 'static/social-hub-preview.html';
const petalPreview = 'static/tutorial/visual/petal-transition-preview.html';
const minimizedPreview = 'static/minimized-chat-message-preview.html';
const init = `${dist}init.js`;
const read = file => fs.readFileSync(file, 'utf8');

function transpile(file) {
  return ts.transpileModule(read(path.join(PACKAGE_ROOT, 'src', file)), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
}

function scheduler(hostPlans) {
  return `(() => {
    const exports = {};
    function require(name) {
      if (name !== '../../domain-sources.json') throw new Error(name);
      return { hostPlans: ${JSON.stringify(hostPlans)} };
    }
    ${transpile('entries/init.ts')}
  })()`;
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
  const hostPlans = {};
  const registry = transpile('runtime-registry.ts');
  const early = ['app-readonly-lock', 'app-terminal-control', 'session-control-store'];
  const requirements = {
    interpage: ['appState', 'nekoCrossWindowBus', 'YuiGuideCommon'],
    'app-audio-playback': ['appState'],
  };
  const provider = (id, names) => {
    const bundle = add(id, `(() => {
      const exports = {};
      ${registry}
      const r = exports.ensureAppShellRegistry();
      const globals = ${JSON.stringify(requirements)};
      for (const name of ${JSON.stringify(names)}) r.registerDomain(name, { init() {}, requiresGlobals: globals[name] });
      const version = '?v=fixture';
      window.lazy = () => import("/static/dist/app-shell/neko-screen-inspection.js" + version);
    })()`);
    for (const name of names) {
      domains[name] ??= { bundle, bundles: [], initScript: init, requiresGlobals: requirements[name] ?? [] };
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
    '@microphone': 'static/js/microphone-input.js',
    '@visit-bridge': 'static/visit/native-cat-bridge.js',
    '@visit-world': 'static/visit/cat-world.js',
    '@curtain': 'static/theater/curtain/loader.js',
  };
  const script = (src, attr = '') => {
    const version = src === markers['@react'] ? '{{ react_chat_asset_version }}' : '{{ static_asset_version }}';
    return `<script src="/${src}?v=${version}"${attr}></script>`;
  };
  for (const [page, text] of Object.entries(pageOrder)) {
    const order = text.split(/\s+/);
    const names = order.filter(name => !name.startsWith('@') && !early.includes(name));
    let html = '<!-- <script src="/static/app/app.js"></script> -->';
    const host = order.find(name => name === '@pet-shell' || name === '@chat-shell');
    const plan = host === '@pet-shell' ? 'pet-all' : 'chat-all';
    if (host) hostPlans[plan] = [];
    if (names.length) {
      if (host) markers[host] = provider(host.slice(1), names);
      else html += script(provider(path.parse(page).name, names));
    }
    while (order.length) {
      if (markers[order[0]]) {
        const src = markers[order.shift()];
        if (host && order.length && !markers[order[0]] && src !== markers['@terminal-boot']) {
          html += script(src, ' data-shell-dependency');
          const group = [];
          while (order.length && !markers[order[0]]) group.push(order.shift());
          hostPlans[plan].push({ after: '/' + src, domains: group });
        } else html += script(src);
        if (src === markers[host]) {
          html += '<script>window.__NEKO_REACT_CHAT_ASSET_VERSION__={{ react_chat_asset_version | tojson }};</script>';
        }
      } else {
        const group = [];
        while (order.length && !markers[order[0]]) group.push(order.shift());
        if (host) hostPlans[plan].push({ after: null, domains: group });
        html += script(init, ` data-init-domain="${host ? plan : group.join(', ')}"`);
      }
    }
    if (page === minimizedPreview) {
      html = `<meta http-equiv="Content-Security-Policy" content="script-src 'self'">` + html.replaceAll('?v={{ static_asset_version }}', '');
    }
    write(page, html);
  }
  for (const page of [socialPreview, petalPreview]) {
    write(page, read(path.join(REPO_ROOT, page)));
    const activation = page.replace('.html', '.js');
    write(activation, read(path.join(REPO_ROOT, activation)));
  }
  // Embed the synthetic plan just as Vite embeds the JSON import. A stale
  // manifest must disagree with the JavaScript already published to dist.
  add('init', scheduler(hostPlans), 'init.js');
  write(manifest, JSON.stringify({ files, domains, hostPlans }));
  return { root, entries, write };
}

test('app-shell entry guard accepts grouped slots, independent hosts, lazy ES and native aliases', async t => {
  const { root, entries, write } = fixture(t);
  const check = () => checkEntrypoints(root, entries);
  await check();

  function changePlan(change) {
    return source => {
      const data = JSON.parse(source);
      change(data.hostPlans['chat-all']);
      return JSON.stringify(data);
    };
  }
  const cases = [
    ['flat JS fallback', manifest, s => s.replace('/app-state.ts', '/app-state.js'), /TypeScript implementation/],
    ['classic src', chat, s => s + '<script src="/static/app/app-new.js?v=2"></script>', /classic script/],
    ['unlisted subpage', 'templates/new.html', () => '<script src="/static/app/new/legacy.js"></script>', /classic script/],
    ['workspace classic src', 'frontend/app-shell/demo.html', () => '<script src="/static/app/legacy.js"></script>', /classic script/],
    ['relative classic src', 'static/native.html', () => '<script src="app/app.js"></script>', /classic script/],
    ['dynamic classic script', 'static/example.js', () => `script.src = '/static/app/again.js'`, /dynamic classic script/],
    ['shared bag in script', 'static/example.js', () => 'window.__appUiParts = {}', /legacy app Parts/],
    ['shared bag in workspace', 'frontend/app-shell/src/fresh.ts',
      () => `Object.defineProperty(globalThis, '__appChatParts', {value: {}})`, /legacy app Parts/],
    ['shared bag in inline code', chat, s => s + `<script>window['__appNewParts'] ||= {}</script>`, /legacy app Parts/],
    ['external ceiling', chat, s => s + '<script src="/extra.js"></script>'.repeat(58), /external script count/],
    ['inline ceiling', 'templates/index.html', s => s + '<script>void 0</script>'.repeat(9), /inline script count/],
    ['activation ceiling', chat, s => s + `<script src="/${init}" data-init-domain="chat-all"></script>`, /activation count/],
    ['wrong host', chat, s => s.replace('chat-all', 'pet-all'), /wrong startup plan/],
    ['missing first group', manifest, changePlan(plan => plan.shift()), /missing initial phase/],
    ['empty host group', manifest, changePlan(plan => { plan[1].domains = []; }), /empty init/],
    ['invalid dependency path', manifest, changePlan(plan => { plan[1].after += '?v=3'; }), /invalid dependency path/],
    ['missing dependency', manifest, changePlan(plan => { plan[1].after = '/static/gone.js'; }), /missing or duplicate script/],
    ['stale compiled plan', manifest, changePlan(plan => plan[1].domains.reverse()), /init.js dispatch/],
    ['unmarked dependency', chat, s => s.replace(' data-shell-dependency', ''), /unmarked dependency/],
    ['unexpected marker', chat, s => s.replace('src="/static/debug', 'data-shell-dependency src="/static/debug'), /unexpected dependency/],
    ...['templates/index.html', chat].map(page => [
      'inline copy of a marked dependency in ' + page, page,
      s => s.replace(/<script src="\/static\/js\/microphone-input\.js[^>]* data-shell-dependency><\/script>/,
        tag => `<script>document.write('${tag.replace('</script>', '<\\/script>')}')</script>${tag}`),
      /inline dependency marker/,
    ]),
    ['duplicate path with different query', chat, s => s + '<script src="/static/js/microphone-input.js?v=2"></script>', /duplicate script/],
    ['mismatched static version', chat,
      s => s.replace('?v={{ static_asset_version }}" data-shell-dependency', '?v=old" data-shell-dependency'), /init.js dispatch/],
    ['same static version with an extra query parameter', chat,
      s => s.replace('?v={{ static_asset_version }}" data-shell-dependency',
        '?v={{ static_asset_version }}&copy=1" data-shell-dependency'), /init.js dispatch/],
    ['mismatched React version', chat,
      s => s.replace('?v={{ react_chat_asset_version }}', '?v=old'), /init.js dispatch/],
    ['missing React version', chat,
      s => s.replace('__NEKO_REACT_CHAT_ASSET_VERSION__', '__WRONG_REACT_VERSION__'), /missing React version/],
    ['async dependency', chat, s => s.replace('data-shell-dependency', 'async data-shell-dependency'), /synchronously/],
    ['module dependency', chat, s => s.replace('data-shell-dependency', 'type="module" data-shell-dependency'), /synchronously/],
    ['deferred dependency', chat, s => s.replace('data-shell-dependency', 'defer data-shell-dependency'), /synchronously/],
    ['foreign dependency', chat, s => s.replace('src="/static/js/microphone', 'src="https://other.invalid/static/js/microphone'), /missing or duplicate script/],
    ['guide too late', chat,
      s => s.replace(/(<script src="\/static\/tutorial\/yui-guide\/common[^>]+><\/script>)(<script [^>]+><\/script>)/,
        '$2$1'), /dependency order/],
    ['visit bridge moved', 'templates/index.html',
      s => s.replace('static/visit/native-cat-bridge.js', 'static/visit/cat-world.js'), /duplicate script/],
    ['preview late policy', petalPreview, s => s.replace('<head>', '<head><script src="before.js"></script>'), /CSP must precede/],
    ['preview delayed provider', socialPreview, s => s.replace('<script src=', '<script defer src='), /load synchronously/],
    ['preview inline', socialPreview, s => s.replace('<body>', '<body><script>run()</script>'), /external scripts/],
    ['preview handler', petalPreview, s => s.replace('<body>', '<body onload="run()">'), /inline event handler/],
    ['preview CSP override', minimizedPreview,
      s => s.replace("script-src 'self'", "script-src 'self'; script-src-elem *"), /preview script CSP/],
    ['preview remote script', socialPreview,
      s => s.replace('src="social-hub-preview.js', 'src="https://external.invalid/social-hub-preview.js'), /external scripts/],
    ['preview missing entry', petalPreview, s => s.replace('petal-transition-preview.js', 'other.js'), /missing preview entry/],
    ['wrong bundle', 'templates/card_maker.html', s => s.replace('neko-card_maker', 'neko-character_card_manager'), /wrong bundle/],
    ['empty slot', 'templates/drawing_guess.html', s => s.replace('app-state,', 'app-state,,'), /empty init/],
    ['late provider', chat, s => s.replace(/(<script src="\/static\/dist.*?<\/script>)(<script .*?<\/script>)/, '$2$1'), /not registered/],
    ['host before terminal init', chat, s => s.replace(/(<script [^>]+data-init-domain="chat-all.*?<\/script>)(<script .*?chat-shell.*?<\/script>)/, '$2$1'), /dependency order/],
    ['async host', chat, s => s.replace('src="/static/dist', 'defer src="/static/dist'), /synchronously/],
    ['duplicate init', 'templates/drawing_guess.html', s => s.replace('app-state,', 'app-state, app-state,'), /duplicate init/],
    ['duplicate provider', chat,
      s => s + '<script src="/static/dist/app-shell/neko-terminal-boot.iife.js"></script>', /duplicate script/],
    ['reordered', 'templates/drawing_guess.html', s => s.replace('app-state, app-audio-playback', 'app-audio-playback, app-state'), /needs appState before activation/],
    ['missing subpage', 'templates/character_card_manager.html', () => null, /character_card_manager/],
    ['lost settings', 'templates/settings_window.html', s => s.replace(', app-settings-window', ''), /domain order/],
    ['lost preview', 'static/minimized-chat-message-preview.html', () => '', /standalone CSP preview/],
    ['wrong full route', router, s => s.replace(/(["'])\/chat_full\1/, '"/chat_missing"'), /chat_full/],
    ['scheduler no-op', init, () => 'void 0;', /init.js dispatch/],
    ['one-shot scheduler', init, s => s.replace("document.addEventListener('load', onDependency, true);",
      "document.addEventListener('load', onDependency, { capture: true, once: true });"), /init.js dispatch/],
    ['untrusted event steals slot', init, s => s.replace('!event.isTrusted', 'false'), /init.js dispatch/],
    ['foreign static query steals slot', init, s => s.replace('url.search !== assetQuery', 'false'), /init.js dispatch/],
    ['checking only v instead of the full static query', init,
      s => s.replace('url.search !== assetQuery', "url.searchParams.get('v') !== new URL(entry.src).searchParams.get('v')"),
      /init.js dispatch/],
    ['foreign React query steals slot', init, s => s.replace("url.searchParams.get('v') !== version", 'false'), /init.js dispatch/],
    ['unmarked dynamic copy steals slot', init,
      s => s.replace("!script.hasAttribute('data-shell-dependency')", 'false'), /init.js dispatch/],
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

test('external preview scripts bind the real controls and resolve local assets', t => {
  function load(page, globals = {}) {
    const dom = new JSDOM(read(path.join(REPO_ROOT, page)), {
      url: 'https://local.invalid/' + page, runScripts: 'outside-only',
    });
    t.after(() => dom.window.close());
    const { document } = Object.assign(dom.window, globals);
    const src = new URL(Array.from(document.scripts).at(-1).src);
    new Script(read(path.join(REPO_ROOT, src.pathname))).runInContext(dom.getInternalVMContext());
    return document;
  }

  let toggles = 0;
  const hub = load(socialPreview, { nekoSocialHub: { toggle() { toggles++; } } });
  hub.querySelector('#preview-btn-social').click();
  assert.equal(toggles, 1);

  const petals = load(petalPreview);
  const image = () => new URL(petals.querySelector('#petalLayer img').src);
  assert.equal(image().search, '?preview=1');
  assert.ok(fs.statSync(path.join(REPO_ROOT, image().pathname)).isFile());
  petals.querySelector('#replayButton').click();
  assert.equal(image().search, '?preview=2');
  petals.querySelector('#themeButton').click();
  assert.ok(petals.body.classList.contains('is-dark'));
});

test('native script completion advances the host exactly once, never a page event or a stale copy', async () => {
  const after = '/static/example.js';
  const plan = [{ after: null, domains: ['early'] }, { after, domains: ['later'] }];
  const code = scheduler({ 'pet-all': plan });
  for (const phase of ['load', 'error', 'missing']) {
    const calls = [];
    const errors = [];
    const signals = [];
    // The only executable inputs are the transpiled entry and this tiny
    // fixture. No template code runs and no fetch is forwarded to the network.
    class LocalScripts extends ResourceLoader {
      fetch(url) {
        if (url === 'https://local.invalid/init.js?v=local') return Promise.resolve(Buffer.from(code));
        if (url === 'https://local.invalid' + after + '?v=local') {
          if (phase === 'error') return Promise.reject(new Error('synthetic resource error'));
          return Promise.resolve(Buffer.from(`
            document.currentScript.dispatchEvent(new Event('load'));
            document.currentScript.dispatchEvent(new Event('error'));
            window.finishedBody();
          `));
        }
        return Promise.resolve(Buffer.from(''));
      }
    }
    const local = phase === 'missing' ? '' : `<script data-shell-dependency src="${after}?v=local"></script>`;
    const dom = new JSDOM(`<script data-init-domain="pet-all" src="/init.js?v=local"></script>
      <script data-shell-dependency src="https://other.invalid${after}?v=local"></script>
      <script data-shell-dependency src="${after}?v=wrong"></script>
      ${local}`, {
      url: 'https://local.invalid/', resources: new LocalScripts(), runScripts: 'dangerously',
      virtualConsole: new VirtualConsole(),
      beforeParse(window) {
        window.__NEKO_APP_SHELL__ = { initDomain(name) { calls.push(name); } };
        window.finishedBody = () => calls.push('end of script body');
        window.addEventListener('error', event => {
          if (!event.error) return;
          event.preventDefault();
          errors.push(event.error.message);
        });
        for (const type of ['load', 'error']) {
          window.document.addEventListener(type, event => {
            if (event.target.src === 'https://local.invalid' + after + '?v=local') {
              signals.push([event.type, event.isTrusted]);
            }
          }, true);
        }
      },
    });
    try {
      await new Promise(resolve => dom.window.addEventListener('load', resolve, { once: true }));
      if (phase === 'missing') {
        assert.deepEqual(calls, ['early']);
        assert.equal(errors.length, 1);
        assert.match(errors[0], /missing startup dependency/);
        // Even a real completion after DOMContentLoaded must be ignored.
        const late = dom.window.document.createElement('script');
        late.src = after + '?v=local';
        late.setAttribute('data-shell-dependency', '');
        await new Promise((resolve, reject) => {
          late.onload = event => { if (event.isTrusted) resolve(); };
          late.onerror = event => { if (event.isTrusted) reject(new Error('late script failed')); };
          dom.window.document.body.append(late);
        });
        assert.deepEqual(calls, ['early', 'end of script body']);
      } else {
        assert.deepEqual(errors, []);
        assert.deepEqual(calls, phase === 'load' ? ['early', 'end of script body', 'later'] : ['early', 'later']);
      }
      assert.deepEqual(signals, phase === 'error'
        ? [['error', true]] : [['load', false], ['error', false], ['load', true]]);
    } finally {
      dom.window.close();
    }
  }
});
