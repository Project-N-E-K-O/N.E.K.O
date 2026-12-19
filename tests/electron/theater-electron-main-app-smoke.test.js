const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { stripTypeScriptTypes } = require('node:module');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const { expandInitDomains } = require('../support/shell-template.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');

function source(relativePath) {
  return fs.readFileSync(path.join(repoRoot, relativePath), 'utf8');
}

test('main app hosts theater runtime while selector remains a child page', () => {
  const index = expandInitDomains(source('templates/index.html'));
  const chat = expandInitDomains(source('templates/chat.html'));
  const selector = source('templates/theater.html');
  const runtime = source('frontend/app-shell/src/features/app-theater-runtime.ts');

  // 三个页面都先加载共享协议，但只有聊天宿主加载胶囊运行时。
  assert.match(index, /\/static\/js\/theater_transport\.js/);
  assert.match(chat, /\/static\/js\/theater_transport\.js/);
  assert.match(selector, /\/static\/js\/theater_transport\.js/);
  assert.match(index, /data-init-domain="app-theater-runtime"/);
  assert.match(chat, /data-init-domain="app-theater-runtime"/);
  assert.doesNotMatch(selector, /data-init-domain="app-theater-runtime"/);
  assert.match(selector, /data-theater-selector-app/);
  assert.match(selector, /\/static\/js\/theater_selector\.js/);
  assert.match(runtime, /new BroadcastChannel\('neko_page_channel'\)/);
  assert.match(runtime, /theater:launch-request/);
  assert.match(runtime, /theater:launch-ready/);
  assert.match(runtime, /theater:selector-ready/);
  assert.match(runtime, /theater:post-end/);
});

test('Node type erasure keeps speech handoff scoped to the sending theater window', {
  skip: typeof stripTypeScriptTypes !== 'function',
}, () => {
  let stripped = false;
  const script = flatDomainScript('static/app/app-theater-runtime.js', {
    appShellPackageJson: 'missing-shell-package.json',
    reactChatPackageJson: 'missing-chat-package.json',
    nodePath: '',
    stripTypeScriptTypes(text, options) {
      assert.equal(options.mode, 'strip');
      stripped = true;
      return stripTypeScriptTypes(text, options);
    },
  });
  assert.ok(stripped);
  const window = new EventTarget();
  const document = new EventTarget();
  document.readyState = 'loading';
  window.document = document;
  window.location = { origin: 'https://theater.test' };
  const context = vm.createContext({ window, document });
  vm.runInContext(source('static/js/theater_transport.js'), context);
  vm.runInContext(script, context);
  const runtime = window.nekoTheaterRuntime;
  const allow = (peer, ids) => window.dispatchEvent(new MessageEvent('message', {
    origin: window.location.origin,
    data: window.nekoTheaterTransport.createMessage('theater-runtime', {
      action: 'theater:speech-allowlist', runtime_instance: peer, request_ids: ids,
    }),
  }));
  assert.equal(runtime.isActive(), false);
  allow('chat-a', ['theater_speech_a']);
  allow('chat-b', ['theater_speech_b']);
  assert.equal(runtime.allowsSpeechCorrelation('theater_speech_a'), true);
  allow('chat-a', []);
  assert.equal(runtime.allowsSpeechCorrelation('theater_speech_a'), false);
  assert.equal(runtime.allowsSpeechCorrelation('theater_speech_b'), true);
});

test('removed free theater runtime cannot leak into main app', () => {
  const files = [
    'main_routers/theater_router.py',
    'services/theater/free_runtime.py',
    'services/theater/free_seed.py',
    'services/theater/free_role_card.py',
    'static/js/theater.js',
    'templates/theater_home.html',
    'templates/theater_numeric.html',
  ];
  files.forEach((relativePath) => {
    assert.equal(fs.existsSync(path.join(repoRoot, relativePath)), false, `${relativePath} should be removed`);
  });

  assert.doesNotMatch(source('app/main_server/web_app.py'), /from main_routers\.theater_router/);
  assert.doesNotMatch(source('frontend/app-shell/src/features/app-theater-runtime.ts'), /\/api\/theater\/free/);
});
