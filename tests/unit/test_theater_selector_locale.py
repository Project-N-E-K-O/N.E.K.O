"""The story selector must re-render its script-written text when the locale arrives.

``theater_selector.js`` starts loading stories on ``DOMContentLoaded`` while
i18next is still fetching its locale file, so the first render uses the Chinese
fallbacks of ``t()``.  The session hint, status badge and saved-performance rows
are written with ``textContent`` (no ``data-i18n``), so ``updatePageTexts()``
cannot fix them.  This scenario runs the real selector against a minimal fake
DOM inside a node ``vm`` context and checks that a later ``localechange``
re-renders those texts in the new language.
"""

from pathlib import Path
import shutil

import pytest

from tests.node_harness import run_node_stdin


ROOT = Path(__file__).resolve().parents[2]

SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const tick = () => new Promise(resolve => setImmediate(resolve));
class FakeElement {
  constructor(key) {
    this.key = key; this.children = []; this.dataset = {}; this.attributes = {}; this.hidden = false;
    this.disabled = false; this._text = ''; this.listeners = {};
    this.classList = { toggle() {}, add() {}, remove() {}, contains: () => false };
  }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
  set textContent(value) { this._text = String(value); this.children = []; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name]; }
  removeAttribute(name) { delete this.attributes[name]; }
  append(...nodes) { this.children.push(...nodes); }
  appendChild(node) { this.children.push(node); return node; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  focus() {}
  click() {}
}
const elements = new Map();
const element = key => { if (!elements.has(key)) elements.set(key, new FakeElement(key)); return elements.get(key); };
const listeners = {}, docListeners = {}, requests = [];
const window = {
  console: { log() {}, info() {}, debug() {}, warn() {}, error() {} },
  location: { origin: 'https://local.test', href: 'https://local.test/theater', search: '' },
  history: { replaceState() {} },
  URL, URLSearchParams,
  setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
  addEventListener: (name, fn) => { (listeners[name] = listeners[name] || []).push(fn); },
  dispatchEvent(event) { for (const fn of listeners[event.type] || []) fn(event); },
  document: {
    getElementById: id => element('#' + id),
    querySelector: selector => element(selector),
    querySelectorAll: () => [],
    createElement: tag => new FakeElement(tag),
    addEventListener: (name, fn) => { docListeners[name] = fn; },
    activeElement: null,
  },
  fetch: url => new Promise(resolve => requests.push({ url, resolve })),
};
window.window = window;
vm.createContext(window);
for (const path of ['static/js/theater_transport.js', 'static/js/theater_selector.js']) {
  vm.runInContext(fs.readFileSync(path, 'utf8'), window, { filename: path });
}
async function respond(pattern, data) {
  for (let i = 0; i < 5 && !requests.some(r => pattern.test(r.url)); i += 1) await tick();
  const index = requests.findIndex(r => pattern.test(r.url));
  assert.ok(index >= 0, '应当发出请求 ' + pattern);
  const [request] = requests.splice(index, 1);
  request.resolve({ status: 200, ok: true, json: async () => data });
  await tick(); await tick(); await tick();
}
async function run() {
  // i18next 尚未就绪：window.t 不存在，首轮渲染只能使用中文回退文案。
  docListeners.DOMContentLoaded();
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', author: 'Author', language: 'zh', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?/, { ok: true, session: { session_id: 'session_a', status: 'active', revision: 5 } });
  await respond(/\/memory\/archives\?/, { ok: true, archives: [
    { session_id: 'old_session', revision: 3, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  const hint = element('#theater-session-hint');
  const badge = element('#theater-session-badge');
  const archiveRow = () => element('#theater-memory-list').children[0];
  assert.equal(badge.textContent, '演出中', '首轮渲染应使用中文回退文案（场景前提）');
  assert.match(archiveRow().textContent, /记录/);

  window.t = key => 'EN:' + key;
  window.dispatchEvent({ type: 'localechange' });
  assert.equal(hint.textContent, 'EN:theater.sessionHintActive', '会话提示必须随语言就绪重新渲染');
  assert.equal(badge.textContent, 'EN:theater.running', '状态徽章必须随语言就绪重新渲染');
  const row = archiveRow().textContent;
  assert.match(row, /EN:theater\.performanceRecordMeta/, '记忆列表行必须随语言就绪重新渲染');
  assert.match(row, /EN:theater\.viewPerformance/);
  assert.match(row, /EN:theater\.pinPerformance/);
  assert.doesNotMatch(row, /记录|查看|收藏/);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_rerenders_script_texts_on_localechange():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    result = run_node_stdin(node, SCRIPT, cwd=str(ROOT), capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, f"Node regression failed:\n{result.stdout}\n{result.stderr}"
    assert result.stdout == "ok", "async scenario did not complete"


def test_failed_story_list_feedback_can_be_retranslated():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    # 语言包没到时只能先写中文，之后由 updatePageTexts 按 data-i18n 重译；清空后不许留键，否则会把字写回来。
    script = SCRIPT.split("async function run() {")[0] + r"""
async function run() {
  docListeners.DOMContentLoaded();
  const index = requests.findIndex(r => /\/stories$/.test(r.url));
  requests.splice(index, 1)[0].resolve({ status: 500, ok: false, json: async () => ({}) });
  await tick(); await tick(); await tick();
  const feedback = element('#theater-inline-feedback');
  assert.equal(feedback.hidden, false);
  assert.match(feedback.textContent, /剧本列表加载失败/);
  assert.equal(feedback.getAttribute('data-i18n'), 'theater.storyListFailed');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = run_node_stdin(node, script, cwd=str(ROOT), capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, f"Node regression failed:\n{result.stdout}\n{result.stderr}"
    assert result.stdout == "ok", "async scenario did not complete"


def test_standalone_selector_start_does_not_claim_activity():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    harness = SCRIPT.split("async function run() {")[0].replace(
        "fetch: url => new Promise(resolve => requests.push({ url, resolve })),",
        "fetch: (url, options) => new Promise(resolve => requests.push({ url, options, resolve })),",
    )
    script = harness + r"""
async function run() {
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?/, { ok: true, session: null });
  await respond(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  element('#theater-start-btn').listeners.click();
  await respond(/\/session\/active\?/, { ok: true, session: null });
  await tick(); await tick();
  const start = requests.find(request => request.url.includes('/session/start'));
  assert.ok(start);
  assert.equal(start.url, '/api/theater-numeric/session/start?claim_activity=false');
  assert.equal(start.options.method, 'POST');
  const payload = JSON.parse(start.options.body);
  assert.equal(payload.character_id, 'cat_a');
  assert.equal(payload.story_id, 'story_a');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = run_node_stdin(node, script, cwd=str(ROOT), capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, f"Node regression failed:\n{result.stdout}\n{result.stderr}"
    assert result.stdout == "ok", "async scenario did not complete"


# The same harness with request options captured, used by the cast scenario below.
_OPTIONS_HARNESS = SCRIPT.split("async function run() {")[0].replace(
    "fetch: url => new Promise(resolve => requests.push({ url, resolve })),",
    "fetch: (url, options) => new Promise(resolve => requests.push({ url, options, resolve })),",
)

# Exposes a small read-only/test-only handle to selector internals so a focused scenario can
# drive several concurrent maintainer-style archive requests without fighting UI busy locks.
_EXPOSED_SELECTOR_HARNESS = _OPTIONS_HARNESS.replace(
    """for (const path of ['static/js/theater_transport.js', 'static/js/theater_selector.js']) {
  vm.runInContext(fs.readFileSync(path, 'utf8'), window, { filename: path });
}""",
    """vm.runInContext(fs.readFileSync('static/js/theater_transport.js', 'utf8'), window, { filename: 'static/js/theater_transport.js' });
let selectorSource = fs.readFileSync('static/js/theater_selector.js', 'utf8');
const selectorTail = '})();';
const selectorTailIndex = selectorSource.lastIndexOf(selectorTail);
selectorSource = selectorSource.slice(0, selectorTailIndex)
  + "window.__theaterInternals = { state: state, bindingReady: bindingReady, maybePromptMemory: maybePromptMemory, selectStory: selectStory, loadStories: loadStories, loadMemoryArchives: loadMemoryArchives, get characterEpoch() { return characterEpoch; }, get memoryArchivesRequestEpoch() { return memoryArchivesRequestEpoch; }, get lastMemoryArchivesRequest() { return lastMemoryArchivesRequest; }, get selectionEpoch() { return storySelectionEpoch; }, reverifyAndPromptPendingMemory: reverifyAndPromptPendingMemory, bumpSelectionEpoch() { storySelectionEpoch += 1; } };"
  + selectorSource.slice(selectorTailIndex);
vm.runInContext(selectorSource, window, { filename: 'static/js/theater_selector.js' });""",
)

# 名册读取总是失败：用于验证开关关闭时页面根本不会读取名册，入口仍走当前角色基线。
_OFF_ROSTER_FAILURE_HARNESS = _OPTIONS_HARNESS.replace(
    "fetch: (url, options) => new Promise(resolve => requests.push({ url, options, resolve })),",
    "fetch: (url, options) => { if (/\\/cast\\/options$/.test(url) && (!options || options.method !== 'POST')) { "
    "(window.__rosterAttempts = window.__rosterAttempts || []).push(url); "
    "return Promise.resolve({ status: 500, ok: false, json: async () => ({ ok: false, reason: 'numeric_cast_options_unavailable' }) }); } "
    "return new Promise(resolve => requests.push({ url, options, resolve })); },",
)

_CAST_OFF_ROSTER_FAILURE_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  // 开关状态读取成功且关闭：名册读取若发生会返回 500，但页面不应依赖或读取它。
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', ended_reason: 'user_exit', revision: 2 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  assert.equal((window.__rosterAttempts || []).length, 0, '开关关闭时不得读取候选名册');
  assert.equal(element('#theater-start-btn').disabled, false, '开关关闭时开始入口不依赖候选名册');
  assert.equal(element('#theater-continue-btn').disabled, false, '开关关闭时继续入口不依赖候选名册');
  const forget = element('#theater-forget-memory-btn');
  assert.equal(forget.disabled, false, '开关关闭时遗忘入口保持可用');
  forget.listeners.click();
  await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, false, '开关关闭时遗忘确认框应正常弹出');
  assert.match(element('#theater-modal-body').textContent, /该剧本/, '遗忘确认应说明删除的是该剧本的记忆');
  element('#theater-modal-cancel').listeners.click();
  await tick(); await tick();
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

_CAST_ENABLE_REREAD_FAILURE_RETRY_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  const error = element('#theater-cast-error');
  const retry = element('#theater-cast-retry-btn');
  const start = element('#theater-start-btn');
  // 初始开关关闭：状态已确认，但名册尚未加载。
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  assert.equal(toggle.disabled, false, '初始关闭状态确认后开关可用');
  // 打开选角并保存成功；保存收尾会补读开关状态与候选名册。
  toggle.checked = true;
  toggle.listeners.change.call(toggle);
  for (let i = 0; i < 8 && !requests.some(r => r.url.endsWith('/cast/options') && r.options.method === 'POST'); i += 1) await tick();
  const saveIndex = requests.findIndex(r => r.url.endsWith('/cast/options') && r.options.method === 'POST');
  assert.ok(saveIndex >= 0, '应当发出保存请求');
  const [save] = requests.splice(saveIndex, 1);
  save.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: true, character_id: '' }) });
  // 补读开关状态失败：保留刚确认的打开绑定，但名册仍未加载，必须显示错误和重试入口。
  await respond(/\/cast\/state$/, { ok: false, reason: 'numeric_cast_state_unavailable' });
  assert.equal(toggle.checked, true, '补读失败不得回滚已确认的开关状态');
  assert.equal(toggle.disabled, false, '补读失败仍保留已确认绑定，开关保持可用');
  assert.equal(select.disabled, true, '名册未加载时下拉保持停用');
  assert.equal(error.hidden, false, '补读失败应显示错误');
  assert.equal(retry.hidden, false, '补读失败应显示重试按钮');
  assert.equal(start.disabled, false, '已确认绑定保留，开演入口不受补读失败影响');
  // 玩家点击重试：重新读取开关状态和候选名册并恢复下拉。
  retry.listeners.click();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: '' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: '', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(error.hidden, true, '重试成功后隐藏错误');
  assert.equal(retry.hidden, true, '重试成功后隐藏重试按钮');
  assert.equal(select.disabled, false, '重试成功后下拉恢复可用');
  assert.equal(select.value, '');
  assert.match(select.textContent, /新猫娘/, '重试成功后应列出候选角色');
  assert.equal(toggle.checked, true, '重试后保持已确认的打开状态');
  assert.equal(start.disabled, false, '重试后开演入口仍可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ROSTER_FAILURE_KEEPS_ACTIONS_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  // 开关打开但候选名册读取失败：开关状态仍能确认绑定，只停用选角下拉，原有入口保持可用。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: false, reason: 'numeric_cast_options_unavailable' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  const error = element('#theater-cast-error');
  const retry = element('#theater-cast-retry-btn');
  assert.equal(error.hidden, false, '名册失败应显示选角读取错误');
  assert.equal(retry.hidden, false, '名册失败应保留重试入口');
  assert.equal(select.disabled, true, '名册失败只停用登台角色下拉');
  assert.equal(select.value, 'cast_b', '名册失败时下拉仍显示已确认的特定登台角色，而不是跟随当前角色');
  assert.equal(toggle.disabled, false, '名册失败不阻断选角开关');
  assert.equal(element('#theater-start-btn').disabled, false, '名册失败不得阻断开演入口');
  assert.equal(toggle.checked, true, '开关仍显示服务端确认的打开状态');
  const forget = element('#theater-forget-memory-btn');
  assert.equal(forget.disabled, false, '名册失败不得阻断遗忘入口');
  forget.listeners.click();
  await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, false, '名册失败时遗忘确认框仍应弹出');
  assert.match(element('#theater-modal-body').textContent, /登台角色/, '不知道角色名时也须标明删除的是登台角色而非当前猫娘');
  assert.doesNotMatch(element('#theater-modal-body').textContent, /当前猫娘/);
  element('#theater-modal-cancel').listeners.click();
  await tick(); await tick();
  retry.listeners.click();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(error.hidden, true, '重试成功后隐藏错误');
  assert.equal(select.disabled, false, '重试成功后下拉恢复可用');
  assert.match(select.textContent, /新猫娘/);
  assert.equal(element('#theater-start-btn').disabled, false, '名册恢复后开演入口仍可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

_CAST_LOADING = r"""
  docListeners.DOMContentLoaded();
  // 先只读开关状态，再按需读取候选名册；记忆中的登台角色随列表、进度、档案和开始请求一起发送（#4548）。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  assert.equal(toggle.checked, true);
  assert.equal(select.hidden, false);
  assert.match(select.textContent, /跟随当前角色/);
  assert.match(select.textContent, /新猫娘/);
  assert.match(select.textContent, /三号猫娘/);
  assert.ok(select.children.some(option => option.value === 'cast_c'), '夹具必须把保存场景要选的角色渲染成真实选项');
  assert.equal(select.value, 'cast_b');
  // 列表请求与开关读取并行，先发出的那份不带角色参数；返回后发现绑定已变，按登台角色重读。
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
"""

_CAST_START_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  element('#theater-start-btn').listeners.click();
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await tick(); await tick();
  const start = requests.find(request => request.url.includes('/session/start'));
  assert.ok(start);
  assert.equal(JSON.parse(start.options.body).character_id, 'cast_b');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

_CAST_OFF_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  // 关闭开关：保存 {enabled: false, character_id: ''}，页面回到当前角色，请求不再带登台角色参数。
  toggle.checked = false;
  toggle.listeners.change();
  for (let i = 0; i < 5 && !requests.some(r => r.url.endsWith('/cast/options') && r.options.method === 'POST'); i += 1) await tick();
  const saves = requests.filter(r => r.url.endsWith('/cast/options') && r.options.method === 'POST');
  assert.equal(saves.length, 1);
  assert.deepEqual(JSON.parse(saves[0].options.body), { enabled: false, character_id: '' });
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '' });
  assert.equal(select.hidden, true);
  assert.equal(toggle.checked, false);
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

# 只响应保存请求：开关读取与保存共用同一个地址，按请求方法区分。
_RESPOND_SAVE = r"""
  async function respondSave(status, data) {
    const isSave = r => r.url.endsWith('/cast/options') && r.options.method === 'POST';
    for (let i = 0; i < 5 && !requests.some(isSave); i += 1) await tick();
    const index = requests.findIndex(isSave);
    assert.ok(index >= 0, '应当发出保存请求');
    const [request] = requests.splice(index, 1);
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
"""

# 首次读取与列表都未返回时先尝试改选角：控件停用且保存被门控拦下；读取失败后显示页内重试。
_CAST_READ_FAILURE_RETRY_SCENARIO = "async function run() {\n" + r"""
  docListeners.DOMContentLoaded();
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  const error = element('#theater-cast-error');
  const retry = element('#theater-cast-retry-btn');
  const start = element('#theater-start-btn');
  toggle.checked = true;
  toggle.listeners.change.call(toggle);
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await tick(); await tick();
  assert.equal(requests.some(r => r.options && r.options.method === 'POST'), false,
    '绑定确认前点击或改选不得发出保存请求');
  await respond(/\/cast\/state$/, { ok: false, reason: 'cast_options_unavailable' });
  assert.equal(toggle.checked, false, '读取失败不得保留被拦下的临时开关状态');
  assert.equal(toggle.disabled, true, '读取失败后选角开关保持停用');
  assert.equal(select.disabled, true, '读取失败后下拉保持停用');
  assert.equal(error.hidden, false, '读取失败应显示页内错误');
  assert.equal(retry.hidden, false, '读取失败应显示页内重试按钮');
  assert.equal(retry.disabled, false, '空闲时重试按钮应可点击');
  assert.equal(start.disabled, true, '绑定确认前开始按钮保持停用');
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  assert.equal(start.disabled, true, '列表加载完成也不能在绑定未确认时开演');
  retry.listeners.click();
  for (let i = 0; i < 8 && !requests.some(r => /\/cast\/state$/.test(r.url)); i += 1) await tick();
  assert.ok(requests.some(r => /\/cast\/state$/.test(r.url)), '点击重试应重新读取选角开关状态');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(error.hidden, true, '重试成功应隐藏错误');
  assert.equal(retry.hidden, true, '重试成功应隐藏重试按钮');
  assert.equal(toggle.disabled, true, '按新绑定重读剧本期间控件保持停用');
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  assert.equal(toggle.disabled, false, '重试并重读完成后开关恢复可用');
  assert.equal(toggle.checked, true, '重试确认的开关状态应落到页面');
  assert.equal(select.value, 'cast_b', '重试确认的登台角色应落到下拉框');
  assert.equal(start.disabled, false, '重试并重读完成后开始按钮恢复可用');
  start.listeners.click();
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await tick(); await tick();
  const startRequest = requests.find(request => request.url.includes('/session/start'));
  assert.ok(startRequest, '绑定确认后应能开演');
  assert.equal(JSON.parse(startRequest.options.body).character_id, 'cast_b',
    '开演请求必须带重试确认的 cast_b');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

_CAST_FAILED_SAVE_SCENARIO = "async function run() {\n" + _CAST_LOADING + _RESPOND_SAVE + r"""
  // 改选另一角色但保存失败：回退到原角色后，按原角色重新读取列表、进度和档案，重载期间控件保持停用。
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await respondSave(500, { ok: false, reason: 'numeric_cast_options_save_failed' });
  assert.ok(requests.every(r => !(/character_id=cast_c/.test(r.url))), '失败的选择不得留在请求里');
  assert.equal(select.value, 'cast_b', '保存失败后下拉框回到原角色');
  assert.equal(toggle.disabled, true, '重载期间开关保持停用');
  assert.ok(requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)), '应当按原角色重新读取剧本');
  assert.ok(!requests.some(r => /character_id=cast_c/.test(r.url)), '失败的选择不得留在请求里');
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  for (let i = 0; i < 6; i += 1) await tick();
  // 重载会清空反馈：失败提示必须在重载结束后仍然可见。
  assert.equal(element('#theater-inline-feedback').hidden, false, '失败提示不得被重载清掉');
  assert.match(element('#theater-inline-feedback').textContent, /保存失败/);
  assert.equal(toggle.disabled, false, '重载结束后开关恢复可用');
  element('#theater-start-btn').listeners.click();
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await tick(); await tick();
  const start = requests.find(request => request.url.includes('/session/start'));
  assert.ok(start);
  assert.equal(JSON.parse(start.options.body).character_id, 'cast_b', '开始请求跟随回退后的角色');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_BINDING_PENDING_GATES_ACTIONS_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  // 首次选角读取尚未返回：列表先按当前角色加载完成，也不能提前开演或操作依赖绑定的控件。
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  const start = element('#theater-start-btn');
  assert.equal(toggle.disabled, true, '选角设置未确认前不得操作选角开关');
  assert.equal(select.disabled, true, '选角设置未确认前不得操作登台角色下拉');
  assert.equal(start.disabled, true, '选角设置未确认前不得开始演绎');
  const beforeClick = requests.length;
  start.listeners.click();
  toggle.checked = true;
  toggle.listeners.change.call(toggle);
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await tick(); await tick();
  assert.equal(requests.length, beforeClick, '控件停用时点击或改选也不得按未确认绑定发起请求');
  assert.ok(!requests.some(request => request.options && request.options.method === 'POST'),
    '选角读取未确认前不得发出保存请求');
  // 服务端确认记住的是 cast_b：旧列表/进度按 A 先返回仍不能开演，须等绑定按 B 重读确认。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  assert.equal(start.disabled, true, '候选名册返回前不得按 A 开演');
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(start.disabled, true, '按 B 重读列表与进度期间开始按钮保持停用');
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  assert.equal(toggle.disabled, false, '服务端确认选角设置后开关应可用');
  assert.equal(toggle.checked, true, '被阻止的临时开关状态不得覆盖服务端确认的开启状态');
  assert.equal(select.disabled, false, '服务端确认选角设置后下拉应可用');
  assert.equal(select.value, 'cast_b', '下拉应显示服务端记住的登台角色 B');
  assert.equal(start.disabled, false, '绑定按 B 重读确认后开始按钮才可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

_CAST_PENDING_RECEIPT_WAITS_FOR_BINDING_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
  // 剧本与当前角色 A 的待处理回执先到；选角设置还没确认前不得用 A 的身份询问归档。
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 1, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 1 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 1,
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  assert.equal(element('#theater-modal').hidden, true, '绑定确认前不得弹出当前角色 A 的归档询问');
  assert.equal(element('#theater-cast-toggle').disabled, true, '绑定确认前选角控件保持停用');
  // 选角设置确认记住的是 cast_b：丢弃 A 的回执，按 cast_b 重读后才询问 B 自己的回执。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 1, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_b', status: 'ended', revision: 2 },
    end_receipt_id: 'receipt_b',
    end_receipt_revision: 2,
    archive_status: 'pending',
    archive_request_id: 'archive_b',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  assert.equal(element('#theater-modal').hidden, false, '绑定确认后应询问 B 自己的待处理回执');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const archiveIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(archiveIndex >= 0, '确认后应保存 B 的待处理回执');
  const [archive] = requests.splice(archiveIndex, 1);
  const payload = JSON.parse(archive.options.body);
  assert.equal(payload.end_receipt_id, 'receipt_b', '归档询问必须对应新增绑定下的 B 回执');
  assert.equal(payload.archive_request_id, 'archive_b');
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_DURING_SAVE_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  // 保存期间切了猫娘：切换发出的读取被保存作废，保存收尾必须再读一次，否则下拉仍列着切换前的角色，
  // 新的当前角色要刷新页面才能选。
  const isState = request => /\/cast\/state$/.test(request.url);
  const isRoster = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
  const isSave = request => /\/cast\/options$/.test(request.url) && request.options.method === 'POST';
  async function settle(predicate, status, data) {
    for (let i = 0; i < 8 && !requests.some(predicate); i += 1) await tick();
    const index = requests.findIndex(predicate);
    assert.ok(index >= 0, '缺少预期的请求');
    const [request] = requests.splice(index, 1);
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  select.value = 'cast_c';
  select.listeners.change.call(select);
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  // 切换发出的开关读取在保存期间返回：作废，不得按它改写列表，也不得继续读候选名册。
  await settle(isState, 200, { ok: true, enabled: true, character_id: 'cast_b' });
  assert.ok(!requests.some(isRoster), '保存期间作废的读取不得继续读取候选名册');
  await settle(isSave, 200, { ok: true, enabled: true, character_id: 'cast_c' });
  // 保存收尾先按新绑定重载剧本：把沿途的非选角请求都应掉，直到补读开关出现。
  for (let i = 0; i < 40; i += 1) {
    if (requests.some(isState)) break;
    const index = requests.findIndex(request => !isState(request) && !isRoster(request) && !isSave(request));
    if (index < 0) { await tick(); continue; }
    const [request] = requests.splice(index, 1);
    request.resolve({ status: 200, ok: true, json: async () => ({ ok: true, session: null, stories: [], archives: [], character_id: 'cast_c' }) });
    await tick();
  }
  assert.ok(requests.some(isState), '保存期间切了角色后必须再读一次开关状态');
  await settle(isState, 200, { ok: true, enabled: true, character_id: 'cast_c' });
  await settle(isRoster, 200, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_a', name: '测试猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  assert.match(element('#theater-cast-select').textContent, /测试猫娘/, '补读必须把新的可登台角色列出来');
  assert.equal(element('#theater-cast-select').value, 'cast_c', '补读带回的绑定应落到下拉框');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_DURING_SAME_BINDING_SAVE_RECOVERS_LIST_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  const isState = request => /\/cast\/state$/.test(request.url);
  const isRoster = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
  const isSave = request => /\/cast\/options$/.test(request.url) && request.options.method === 'POST';
  const isStories = request => /\/theater-numeric\/stories(\?|$)/.test(request.url);
  // 重新选择下拉框里已选中的角色：提交值与页面原值相同，保存收尾不会因绑定变化重载列表。
  select.value = 'cast_b';
  select.listeners.change.call(select);
  for (let i = 0; i < 8 && !requests.some(isSave); i += 1) await tick();
  assert.ok(requests.some(isSave), '重新选择同一角色也应发出保存请求（场景前提）');
  // 保存期间切了猫娘：切换发出的读取一定被保存作废，旧视图随作废清空。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  const stateIndex = requests.findIndex(isState);
  assert.ok(stateIndex >= 0, '角色切换后应读取选角开关状态');
  const [stateRequest] = requests.splice(stateIndex, 1);
  stateRequest.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: true, character_id: 'cast_b' }) });
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(requests.some(isRoster), false, '保存期间作废的读取不得继续读取候选名册');
  assert.equal(requests.some(isStories), false, '保存期间作废的读取不得自行重载列表');
  // 保存确认值与原值相同：收尾仍须按确认绑定重读列表，否则当前角色为空、开始与选角入口永久停用。
  const saveIndex = requests.findIndex(isSave);
  assert.ok(saveIndex >= 0, '保存请求应仍在途');
  const [saveRequest] = requests.splice(saveIndex, 1);
  saveRequest.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: true, character_id: 'cast_b' }) });
  for (let i = 0; i < 10 && !requests.some(isStories); i += 1) await tick();
  assert.ok(requests.some(isStories), '视图被作废后保存收尾必须重读列表');
  const reloadIndex = requests.findIndex(isStories);
  const [reload] = requests.splice(reloadIndex, 1);
  assert.match(reload.url, /character_id=cast_b$/, '重载必须使用保存确认的绑定');
  reload.resolve({ status: 200, ok: true, json: async () => ({ ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] }) });
  for (let i = 0; i < 6; i += 1) await tick();
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  // 保存收尾补读被作废的开关状态与候选名册。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(element('#theater-start-btn').disabled, false, '视图被作废后保存收尾重读列表应恢复开演入口');
  assert.equal(element('#theater-cast-toggle').disabled, false, '保存收尾重读列表后选角开关应恢复可用');
  assert.equal(element('#theater-cast-select').value, 'cast_b', '补读应保留已确认的登台角色');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_DURING_SAVE_POST_FIRST_RECOVERS_LIST_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  const isState = request => /\/cast\/state$/.test(request.url);
  const isSave = request => /\/cast\/options$/.test(request.url) && request.options.method === 'POST';
  const isStories = request => /\/theater-numeric\/stories(\?|$)/.test(request.url);
  // 同上一个场景，但保存响应先于切换发出的开关读取返回：收尾判定时那份读取仍在途，
  // 只按“读取过期后补标记”处理会漏掉，必须按被作废的视图本身判断。
  select.value = 'cast_b';
  select.listeners.change.call(select);
  for (let i = 0; i < 8 && !requests.some(isSave); i += 1) await tick();
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  assert.equal(requests.filter(isState).length, 1, '角色切换应发出一次开关读取（场景前提）');
  const saveIndex = requests.findIndex(isSave);
  assert.ok(saveIndex >= 0, '保存请求应仍在途');
  const [saveRequest] = requests.splice(saveIndex, 1);
  saveRequest.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: true, character_id: 'cast_b' }) });
  for (let i = 0; i < 10 && !requests.some(isStories); i += 1) await tick();
  assert.ok(requests.some(isStories), '保存先返回时收尾也必须按被作废的视图重读列表');
  const reloadIndex = requests.findIndex(isStories);
  const [reload] = requests.splice(reloadIndex, 1);
  reload.resolve({ status: 200, ok: true, json: async () => ({ ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] }) });
  for (let i = 0; i < 6; i += 1) await tick();
  // 切换发出的那份读取此时已过期：返回后不得再改写绑定或再发列表请求。
  const staleIndex = requests.findIndex(isState);
  assert.ok(staleIndex >= 0, '切换发出的开关读取应仍在途');
  const [staleState] = requests.splice(staleIndex, 1);
  staleState.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: false, character_id: '' }) });
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(requests.filter(isStories).length, 0, '过期读取不得再补发列表请求');
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(element('#theater-cast-toggle').checked, true, '过期读取不得改写已确认的开关状态');
  assert.equal(element('#theater-start-btn').disabled, false, '保存先返回时重读列表后开演入口应恢复可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_DURING_IMPORT_KEEPS_IMPORTED_STORY_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  const isStories = request => /\/theater-numeric\/stories(\?|$)/.test(request.url);
  // 角色切换的选角读取在途时导入新剧本：导入后的列表刷新仍在途，切换确认不得另起重载把它作废。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  await respond(/\/packages\/import$/, { ok: true, package: { story_id: 'story_new' } });
  for (let i = 0; i < 8 && !requests.some(isStories); i += 1) await tick();
  assert.equal(requests.filter(isStories).length, 1, '导入成功后应按当前绑定刷新一次列表');
  // 切换的选角读取返回且绑定不变：导入的列表请求在途，确认后不得另发列表请求取代它。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await tick(); await tick();
  assert.equal(requests.filter(isStories).length, 1, '切换确认不得另发列表请求取代在途的导入刷新');
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_new&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_new&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const cards = element('#theater-story-list').children;
  const imported = cards.find(card => card.dataset.storyId === 'story_new');
  assert.ok(imported, '导入的剧本应出现在列表');
  assert.equal(imported.getAttribute('aria-selected'), 'true', '切换确认不得把选择退回导入前的剧本');
  assert.match(element('#theater-inline-feedback').textContent, /导入成功/, '导入应提示成功');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ACTIVE_SCENARIO = "async function run() {\n" + _CAST_LOADING.replace(
    "{ ok: true, session: null }",
    "{ ok: true, session: { session_id: 'session_a', status: 'active', revision: 3 } }",
) + r"""
  // 舞台正在演这场戏：此时改选登台角色会让结束回执按新绑定去查而丢失，两个控件保持停用。
  assert.equal(toggle.disabled, true, '演出进行中开关保持停用');
  assert.equal(select.disabled, true, '演出进行中下拉框保持停用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_PENDING_RECEIPT_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  docListeners.DOMContentLoaded();
  // 弹窗渲染会取容器内的 .theater-modal 节点并判断焦点节点类型；夹具补上最小替身。
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  // 页面恢复一场已结束、归档还挂着的会话：先记下待处理回执再询问是否写入记忆，期间选角控件停用。
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/, '应当询问是否写入记忆');
  assert.equal(toggle.disabled, true, '回执待处理期间开关停用');
  // 玩家选择「记下本次演绎」：回执消费完成后控件必须立刻恢复，不能等下一次忙碌状态变化。
  element('#theater-modal-confirm').listeners.click();
  await respond(/\/session\/archive$/, { ok: true });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  assert.equal(toggle.disabled, false, '处理完回执后开关恢复可用');
  assert.equal(select.disabled, false, '处理完回执后下拉框恢复可用');
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_DECIDED_SAVE_TAKES_OVER_IN_FLIGHT_PIN_REFRESH_SCENARIO = r"""async function run() {
  async function takeRequest(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const request = requests.find(item => !item.taken && pattern.test(item.url));
      if (request) { request.taken = true; return request; }
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  function resolveRequest(request, data) {
    request.settled = true;
    request.resolve({ status: 200, ok: true, json: async () => data });
  }
  function findPin(sessionId) {
    const nodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        nodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return nodes.find(child => child.dataset
      && child.dataset.theaterPinSession
      && child.dataset.theaterPinSession === sessionId);
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
  });
  await respond(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/, '应当询问是否写入记忆');

  const api = window.__theaterInternals;
  assert.ok(api, '场景前提：测试应暴露选剧内部状态');
  // 玩家刚点过收藏：收藏刷新还在途，服务端其实已经写入成功。
  const pinPromise = api.loadMemoryArchives('story_a', undefined, 'pin');
  const pinRefresh = await takeRequest(/\/memory\/archives\?story_id=story_a/);
  const epochWithPin = api.memoryArchivesRequestEpoch;

  // 玩家确认「记下本次演绎」：收尾的列表刷新必须等在途的收藏刷新，不能另发一次把它判废。
  element('#theater-modal-confirm').listeners.click();
  await respond(/\/session\/archive$/, { ok: true });
  await settle();
  assert.equal(api.memoryArchivesRequestEpoch, epochWithPin,
    '收尾补读应先等在途的收藏刷新，而不是推进世代把它的成功响应作废');

  resolveRequest(pinRefresh, { ok: true, archives: [
    { session_id: 'session_a', revision: 6, episode_status: 'completed', pinned: true },
  ] });
  await Promise.all([pinPromise]);
  await settle();
  const pinButton = findPin('session_a');
  assert.ok(pinButton, '采用在途收藏刷新的结果后应渲染该档案');
  assert.match(pinButton.textContent, /取消收藏/, '收藏刷新的成功响应必须落到按钮上，不得被收尾补读判废');

  // 采用结果后仍需补读一次，确认列表包含刚记下的档案。
  const reread = await takeRequest(/\/memory\/archives\?story_id=story_a/);
  resolveRequest(reread, { ok: true, archives: [
    { session_id: 'session_a', revision: 6, episode_status: 'completed', pinned: true },
  ] });
  await settle();
  assert.match(element('#theater-inline-feedback').textContent, /已记下/,
    '补读成功后应提示本次演绎已记下');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_DECIDED_SAVE_REPORTS_SAVE_WHEN_LIST_REFRESH_FAILS_SCENARIO = r"""async function run() {
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
  });
  await respond(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/, '应当询问是否写入记忆');

  element('#theater-modal-confirm').listeners.click();
  await respond(/\/session\/archive$/, { ok: true });
  await settle();
  const reread = requests.find(request => /\/memory\/archives\?/.test(request.url));
  assert.ok(reread, '回执消费后应补读档案列表');
  reread.resolve({ status: 503, ok: false, json: async () => ({ ok: false }) });
  await settle();

  const feedback = element('#theater-inline-feedback').textContent;
  assert.match(feedback, /已记下/, '列表刷新失败时仍要告诉玩家本次演绎已记下');
  assert.match(feedback, /刷新失败/, '应提示档案列表刷新失败');
  assert.doesNotMatch(feedback, /档案列表读取失败/, '不得只报通用读取错误而抹掉已确认的保存结论');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_FORGET_CONFIRM_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  // 忘记剧本删的是所选角色的记忆，确认框必须写明这个角色，不能再说“当前猫娘”。
  element('#theater-forget-memory-btn').listeners.click();
  await tick();
  assert.match(element('#theater-modal-body').textContent, /新猫娘/, '确认框必须写明删除的是哪个角色');
  assert.doesNotMatch(element('#theater-modal-body').textContent, /当前猫娘/);
  element('#theater-modal-cancel').listeners.click();
  await tick(); await tick();
  assert.ok(!requests.some(request => /\/memory\/forget$/.test(request.url)), '取消后不得删除记忆');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ARCHIVE_OUTCOME_VERIFY_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const firstIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(firstIndex >= 0, '玩家确认后应发出归档请求');
  const [firstArchive] = requests.splice(firstIndex, 1);
  const firstPayload = JSON.parse(firstArchive.options.body);
  // 网络异常中断：保存结果不明，必须先回读 /session/active，不能直接恢复保存/跳过询问。
  firstArchive.resolve(Promise.reject(new Error('network dropped')));
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?/.test(r.url)); i += 1) await tick();
  const checkIndex = requests.findIndex(r => /\/session\/active\?/.test(r.url));
  assert.ok(checkIndex >= 0, '保存结果不明时应回读当前会话');
  const [check] = requests.splice(checkIndex, 1);
  check.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'written',
    archive_request_id: 'archive_a',
    archive_public_pending: true,
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const retryIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(retryIndex >= 0, '确认摘要已写入后应转入冷档补发');
  assert.equal(element('#theater-modal').hidden, true, '确认 written 后不得恢复保存/跳过询问');
  const [retry] = requests.splice(retryIndex, 1);
  assert.deepEqual(JSON.parse(retry.options.body), firstPayload, '补发必须复用同一回执与归档请求 ID');
  retry.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  assert.equal(toggle.disabled, false, '补发完成后开关恢复可用');
  assert.equal(select.disabled, false, '补发完成后下拉框恢复可用');
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '不得发送跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ARCHIVE_WRITING_RECOVERY_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 6,
    archive_status: 'writing',
    archive_request_id: '',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  assert.match(element('#theater-modal-body').textContent, /上次记录可能中断/, 'writing 回执应说明重试会重新保存');
  assert.equal(element('#theater-cast-toggle').disabled, true, 'writing 回执核对期间选角控件保持锁定');

  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a&character_id=cast_b$/.test(r.url)); i += 1) await tick();
  let index = requests.findIndex(r => /\/session\/active\?story_id=story_a&character_id=cast_b$/.test(r.url));
  assert.ok(index >= 0, '点击重试核对后应先回读当前会话');
  const [check] = requests.splice(index, 1);
  check.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 6,
    archive_status: 'writing',
    archive_request_id: 'server_archive_b',
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  index = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(index >= 0, '核对仍为 writing 且回执属于当前会话时，应使用服务端请求 ID 重新提交保存');
  const [recovery] = requests.splice(index, 1);
  const recoveryPayload = JSON.parse(recovery.options.body);
  assert.deepEqual(recoveryPayload, {
    story_id: 'story_a',
    session_id: 'session_a',
    revision: 6,
    end_receipt_id: 'receipt_a',
    archive_request_id: 'server_archive_b',
  }, '跨窗口恢复必须采用服务端非空请求 ID 并发送完整回执');
  recovery.resolve({ status: 200, ok: true, json: async () => ({
    ok: true, archive_status: 'written', archive_public_pending: false,
  }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  assert.equal(element('#theater-modal').hidden, true, '恢复保存成功后应关闭核对弹窗');
  assert.match(element('#theater-inline-feedback').textContent, /本次演绎已记下/);
  assert.equal(element('#theater-cast-toggle').disabled, false, '恢复保存完成后应恢复选角控件');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '恢复保存不得发送跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_STORY_LIST_RETRY_SCENARIO = "async function run() {\n" + _CAST_LOADING + _RESPOND_SAVE + r"""
  // 已确认 B 后改选 C，但按 C 读取剧本列表失败：保留绑定相关操作的停用状态，
  // 同时提供页内重试，并允许关闭选角开关退回当前角色。
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await respondSave(200, { ok: true, enabled: true, character_id: 'cast_c' });
  await respond(/\/stories\?character_id=cast_c$/, { ok: false, reason: 'stories_unavailable' });
  await tick(); await tick();
  const error = element('#theater-cast-error');
  const errorText = element('#theater-cast-error-text');
  const retry = element('#theater-cast-retry-btn');
  assert.equal(error.hidden, false, '列表读取失败应显示页内错误');
  assert.equal(retry.hidden, false, '列表读取失败应显示页内重试按钮');
  assert.match(errorText.textContent, /剧本列表加载失败，请重试/, '选角行列表错误配页内重试按钮时必须提示重试而非刷新整页');
  assert.equal(toggle.disabled, false, '列表失败时关闭选角开关必须保持可用');
  assert.equal(toggle.checked, true, '已确认的选角开关状态保持不变');
  assert.equal(select.disabled, true, '列表失败期间登台角色下拉保持停用');
  assert.equal(element('#theater-start-btn').disabled, true, '列表失败期间开演入口保持停用');
  assert.equal(element('#theater-continue-btn').disabled, true, '列表失败期间继续入口保持停用');
  assert.equal(element('#theater-forget-memory-btn').disabled, true, '列表失败期间遗忘入口保持停用');
  const beforeClick = requests.length;
  element('#theater-start-btn').listeners.click();
  await tick(); await tick();
  assert.equal(requests.length, beforeClick, '绑定未恢复时点击开演不得发出请求');
  // 点击重试：按已确认的 cast_c 重新读取列表，成功后恢复开演。
  retry.listeners.click();
  for (let i = 0; i < 8 && !requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)); i += 1) await tick();
  assert.ok(requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)),
    '重试必须按已确认的 cast_c 重新读取剧本列表');
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_c$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  await tick(); await tick();
  assert.equal(error.hidden, true, '重试成功后隐藏错误');
  assert.equal(retry.hidden, true, '重试成功后隐藏重试按钮');
  assert.equal(element('#theater-start-btn').disabled, false, '列表恢复后开演入口恢复可用');
  assert.equal(element('#theater-forget-memory-btn').disabled, false, '列表恢复后遗忘入口恢复可用');
  element('#theater-start-btn').listeners.click();
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await tick(); await tick();
  const start = requests.find(request => request.url.includes('/session/start'));
  assert.ok(start, '列表重试成功后应能开演');
  assert.equal(JSON.parse(start.options.body).character_id, 'cast_c', '开演请求必须使用重试确认的 cast_c');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_STORY_LIST_RETRY_AFTER_INITIAL_FAILURE_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  const error = element('#theater-cast-error');
  const retry = element('#theater-cast-retry-btn');
  const start = element('#theater-start-btn');
  async function resolveLast(pattern, data) {
    const indexes = requests.map((request, idx) => pattern.test(request.url) ? idx : -1).filter(idx => idx >= 0);
    assert.ok(indexes.length, '缺少请求 ' + pattern);
    const [request] = requests.splice(indexes[indexes.length - 1], 1);
    request.resolve({ status: 200, ok: true, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  // 首次列表先失败，而 /cast/state 尚未返回：此时页面给出列表重试入口。
  await respond(/\/stories$/, { ok: false, reason: 'stories_unavailable' });
  assert.equal(error.hidden, false, '首次列表失败应显示错误');
  assert.equal(retry.hidden, false, '首次列表失败应显示重试按钮');
  assert.equal(retry.disabled, false, '首次列表失败时重试按钮应可点击');
  assert.equal(toggle.disabled, true, '选角状态未确认时开关保持停用');
  assert.equal(start.disabled, true, '列表未加载成功时开演保持停用');
  // 点击列表重试：它会开启新的角色世代，因此必须在当前世代重新读取 /cast/state。
  retry.listeners.click();
  for (let i = 0; i < 8 && requests.filter(r => /\/cast\/state$/.test(r.url)).length < 2; i += 1) await tick();
  assert.equal(requests.filter(r => /\/cast\/state$/.test(r.url)).length, 2,
    '列表重试必须在新世代补读选角状态，而不是让旧读取被作废后无人补读');
  // 先返回新世代的 /cast/state 与候选名册；旧世代的 /cast/state 稍后返回，必须被丢弃。
  await resolveLast(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  for (let i = 0; i < 8 && !requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)); i += 1) await tick();
  assert.ok(requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)),
    '补读选角状态后应按新确认的 cast_b 读取列表');
  const oldStateIndex = requests.findIndex(r => /\/cast\/state$/.test(r.url));
  assert.ok(oldStateIndex >= 0, '旧世代的 /cast/state 应答应仍在途');
  const [oldState] = requests.splice(oldStateIndex, 1);
  oldState.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: false, character_id: '' }) });
  for (let i = 0; i < 4; i += 1) await tick();
  assert.equal(toggle.checked, true, '旧世代 /cast/state 响应不得覆盖新确认的开关状态');
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await tick(); await tick();
  assert.equal(error.hidden, true, '重试成功后隐藏错误');
  assert.equal(retry.hidden, true, '重试成功后隐藏重试按钮');
  assert.equal(toggle.disabled, false, '重试成功后选角开关恢复可用');
  assert.equal(toggle.checked, true, '选角开关保持已确认的打开状态');
  assert.equal(select.disabled, false, '重试成功后登台角色下拉恢复可用');
  assert.equal(select.value, 'cast_b', '下拉应使用重试补读确认的 cast_b');
  assert.equal(start.disabled, false, '列表重试成功后开演恢复可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_STORY_LIST_FAILURE_ALLOWS_TURNING_CAST_OFF_SCENARIO = "async function run() {\n" + _CAST_LOADING + _RESPOND_SAVE + r"""
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await respondSave(200, { ok: true, enabled: true, character_id: 'cast_c' });
  await respond(/\/stories\?character_id=cast_c$/, { ok: false, reason: 'stories_unavailable' });
  await tick(); await tick();
  assert.equal(toggle.disabled, false, '列表失败时仍应允许关闭选角开关');
  toggle.checked = false;
  toggle.listeners.change.call(toggle);
  await respondSave(200, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await tick(); await tick();
  assert.equal(element('#theater-cast-error').hidden, true, '关闭选角并重载成功后隐藏列表错误');
  assert.equal(element('#theater-cast-retry-btn').hidden, true, '关闭选角并重载成功后隐藏重试按钮');
  assert.equal(toggle.checked, false, '选角开关应保持关闭');
  assert.equal(toggle.disabled, false, '关闭并重载完成后开关恢复可用');
  assert.equal(element('#theater-start-btn').disabled, false, '退回当前角色后开演入口恢复可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ROSTER_RETRY_RECOVERS_FAILED_STORY_LIST_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  const error = element('#theater-cast-error');
  const retry = element('#theater-cast-retry-btn');
  const start = element('#theater-start-btn');
  // 先确认选角开关与绑定，但名册读取失败；首次列表也失败。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: false, reason: 'numeric_cast_options_unavailable' });
  await respond(/\/stories$/, { ok: false, reason: 'stories_unavailable' });
  await tick(); await tick();
  assert.equal(error.hidden, false, '名册与列表都失败时应显示错误');
  assert.equal(retry.hidden, false, '应显示页内重试按钮');
  assert.equal(start.disabled, true, '列表未恢复时开演保持停用');
  // 名册恢复后首次点击重试：绑定没有变化，但列表仍失败的标志必须触发重读。
  retry.listeners.click();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  for (let i = 0; i < 8 && !requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)); i += 1) await tick();
  assert.ok(requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)),
    '名册恢复后的首次点击必须直接重读剧本列表');
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await tick(); await tick();
  assert.equal(error.hidden, true, '一次点击重试成功后应隐藏错误');
  assert.equal(retry.hidden, true, '一次点击重试成功后应隐藏重试按钮');
  assert.equal(toggle.disabled, false, '重试成功后选角开关恢复可用');
  assert.equal(select.disabled, false, '重试成功后登台角色下拉恢复可用');
  assert.equal(start.disabled, false, '重试成功后开演入口恢复可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_STORY_LIST_RETRY_IMPORT_PREFIX = r"""
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await respondSave(200, { ok: true, enabled: true, character_id: 'cast_c' });
  await respond(/\/stories\?character_id=cast_c$/, { ok: false, reason: 'stories_unavailable' });
  await tick(); await tick();
  element('#theater-cast-retry-btn').listeners.click();
  const retryRequest = await waitFor(/\/stories\?character_id=cast_c$/);
  // 列表重试在途时导入新剧本：后发出的列表请求让旧重试请求过期。
  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_imported' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_imported' } });
  const importedListRequest = await waitFor(/\/stories\?character_id=cast_c$/);
  await resolveRequest(importedListRequest, 200, { ok: true, character_id: 'cast_c', stories: [
    { story_id: 'story_imported', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  const activeRequest = await waitFor(/\/session\/active\?story_id=story_imported&character_id=cast_c$/);
  await resolveRequest(activeRequest, 200, { ok: true, session: null });
  const archivesRequest = await waitFor(/\/memory\/archives\?story_id=story_imported&character_id=cast_c$/);
  await resolveRequest(archivesRequest, 200, { ok: true, archives: [] });
  const memoryRequest = await waitFor(/\/memory\/stories\?character_id=cast_c$/);
  await resolveRequest(memoryRequest, 200, { ok: true, character_id: 'cast_c', stories: [] });
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(element('#theater-cast-error').hidden, true, '导入成功后列表应正常显示');
  assert.equal(element('#theater-story-list').children.length, 1, '导入后列表应只有新剧本');
  assert.equal(element('#theater-story-list').children[0].dataset.storyId, 'story_imported');
"""


_CAST_STORY_LIST_RETRY_STALE_SUCCESS_SCENARIO = "async function run() {\n" + _CAST_LOADING + _RESPOND_SAVE + _CAST_STORY_LIST_RETRY_IMPORT_PREFIX + r"""
  retryRequest.resolve({ status: 200, ok: true, json: async () => ({ ok: true, character_id: 'cast_c', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] }) });
  for (let i = 0; i < 8; i += 1) await tick();
  const cards = element('#theater-story-list').children;
  assert.equal(cards.length, 1, '过期列表响应不得写入旧列表');
  assert.equal(cards[0].dataset.storyId, 'story_imported', '导入后的新剧本必须保留');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_STORY_LIST_RETRY_STALE_FAILURE_SCENARIO = "async function run() {\n" + _CAST_LOADING + _RESPOND_SAVE + _CAST_STORY_LIST_RETRY_IMPORT_PREFIX + r"""
  retryRequest.resolve({ status: 503, ok: false, json: async () => ({ ok: false, reason: 'stories_unavailable' }) });
  for (let i = 0; i < 8; i += 1) await tick();
  assert.equal(element('#theater-cast-error').hidden, true, '过期列表失败不得显示错误');
  assert.equal(element('#theater-cast-retry-btn').hidden, true, '过期列表失败不得显示重试按钮');
  assert.match(element('#theater-inline-feedback').textContent, /导入成功/, '过期列表失败不得覆盖导入成功提示');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /剧本列表加载失败/, '过期列表失败不得发布列表错误');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_STORY_LIST_RETRY_PRESERVES_MANUAL_SELECTION_SCENARIO = "async function run() {\n" + _RESPOND_SAVE + r"""
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const select = element('#theater-cast-select');
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await respondSave(200, { ok: true, enabled: true, character_id: 'cast_c' });
  await respond(/\/stories\?character_id=cast_c$/, { ok: false, reason: 'stories_unavailable' });
  await tick(); await tick();
  element('#theater-cast-retry-btn').listeners.click();
  const retryRequest = await waitFor(/\/stories\?character_id=cast_c$/);
  const oldCards = element('#theater-story-list').children;
  assert.equal(oldCards.length, 2, '列表重试期间旧列表应仍可点击');
  oldCards[1].listeners.click();
  await tick(); await tick();
  assert.equal(element('#theater-story-list').children[1].getAttribute('aria-selected'), 'true',
    '点击后旧列表应选中 Story B');
  retryRequest.resolve({ status: 200, ok: true, json: async () => ({ ok: true, character_id: 'cast_c', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] }) });
  for (let i = 0; i < 8; i += 1) await tick();
  assert.equal(element('#theater-story-list').children.length, 2);
  assert.equal(element('#theater-story-list').children[1].getAttribute('aria-selected'), 'true',
    '列表重试返回后应保留玩家重试期间选中的 Story B');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ROSTER_RETRY_PRESERVES_MANUAL_SELECTION_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  // 角色切换后的重读失败，且名册也读取失败：先确认绑定再重读，页面保留旧列表并显示页内重试。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  assert.equal(requests.some(request => /\/stories\?/.test(request.url)), false,
    '角色切换后必须先确认绑定，再按确认后的绑定请求列表');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: false, reason: 'numeric_cast_options_unavailable' });
  const failedList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(failedList, 503, { ok: false, reason: 'stories_unavailable' });
  await tick(); await tick();
  assert.equal(element('#theater-cast-error').hidden, false, '名册与列表失败应显示页内重试');
  element('#theater-cast-retry-btn').listeners.click();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  const retryList = await waitFor(/\/stories\?character_id=cast_b$/);
  const oldCards = element('#theater-story-list').children;
  assert.equal(oldCards.length, 2, '重试期间旧列表应仍可点击');
  oldCards[1].listeners.click();
  const activeB = await waitFor(/\/session\/active\?story_id=story_b&character_id=cast_b$/);
  await resolveRequest(activeB, 200, { ok: true, session: null });
  const archivesB = await waitFor(/\/memory\/archives\?story_id=story_b&character_id=cast_b$/);
  await resolveRequest(archivesB, 200, { ok: true, archives: [] });
  await resolveRequest(retryList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  for (let i = 0; i < 10; i += 1) {
    const activeIndex = requests.findIndex(r => /\/session\/active\?story_id=story_b&character_id=cast_b$/.test(r.url));
    if (activeIndex >= 0) {
      const [request] = requests.splice(activeIndex, 1);
      await resolveRequest(request, 200, { ok: true, session: null });
      continue;
    }
    const archivesIndex = requests.findIndex(r => /\/memory\/archives\?story_id=story_b&character_id=cast_b$/.test(r.url));
    if (archivesIndex >= 0) {
      const [request] = requests.splice(archivesIndex, 1);
      await resolveRequest(request, 200, { ok: true, archives: [] });
      continue;
    }
    await tick();
  }
  await tick(); await tick();
  const cards = element('#theater-story-list').children;
  assert.equal(cards[1].getAttribute('aria-selected'), 'true',
    '名册重试触发的列表重载返回后应保留玩家重试期间选中的 Story B');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_CONFIRMS_BINDING_BEFORE_RELOADING_STORIES_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  // 另一窗口关闭选角后收到角色切换：不得先用旧登台角色请求列表（会 409 并短暂显示加载失败），
  // 应先确认服务端绑定，再按确认后的绑定重载列表。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  assert.equal(requests.some(request => /character_id=cast_b/.test(request.url)), false,
    '绑定确认前不得继续使用旧登台角色请求列表或会话');
  const castStateIndex = requests.findIndex(request => /\/cast\/state$/.test(request.url));
  assert.ok(castStateIndex >= 0, '角色切换后应先读取选角开关状态');
  const [castState] = requests.splice(castStateIndex, 1);
  castState.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: false, character_id: '' }) });
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(requests.some(request => /\/stories\?character_id=cast_b$/.test(request.url)), false,
    '服务端确认关闭选角后不得再带旧登台角色读取列表');
  await respond(/\/stories$/, { ok: true, character_id: 'cat_c', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_c', stories: [] });
  assert.equal(element('#theater-inline-feedback').hidden, true, '确认绑定后按新绑定重载不应显示列表加载失败');
  assert.equal(element('#theater-start-btn').disabled, false, '确认后的当前角色路径应可开演');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_STALE_BINDING_READ_DOES_NOT_RELOAD_NEW_VIEW_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  // 连续两次角色切换：第一轮开关读取已过期，返回后不得无条件重载而作废第二轮刚建立的视图。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  assert.equal(requests.filter(request => /\/cast\/state$/.test(request.url)).length, 2,
    '两次角色切换应各发出一次开关读取');
  const firstStateIndex = requests.findIndex(request => /\/cast\/state$/.test(request.url));
  const [firstState] = requests.splice(firstStateIndex, 1);
  firstState.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: false, character_id: '' }) });
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(requests.some(request => /\/stories/.test(request.url)), false,
    '过期开关结果不得触发列表重载');
  assert.equal(requests.filter(request => /\/cast\/state$/.test(request.url)).length, 1,
    '第二轮开关读取仍应在途');
  assert.equal(element('#theater-cast-toggle').checked, true, '过期结果不得改写页面绑定');
  const secondStateIndex = requests.findIndex(request => /\/cast\/state$/.test(request.url));
  const [secondState] = requests.splice(secondStateIndex, 1);
  secondState.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: true, character_id: 'cast_c' }) });
  await tick(); await tick(); await tick();
  assert.equal(requests.some(request => /\/stories/.test(request.url)), false,
    '第二轮绑定确认前不得请求列表');
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  assert.equal(requests.some(request => /\/stories\?character_id=cast_b$/.test(request.url)), false,
    '最新绑定确认后不得再按旧登台角色请求列表');
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_c$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  assert.equal(element('#theater-inline-feedback').hidden, true,
    '列表与记忆剧本返回同一个当前角色时不得显示记忆剧本读取失败');
  assert.equal(element('#theater-cast-select').value, 'cast_c', '最新绑定应落到下拉框');
  assert.equal(element('#theater-start-btn').disabled, false, '最新绑定重载完成后开演入口应可用');
  // 开演请求必须使用最新绑定对应的当前角色，不能退回切换前的角色。
  element('#theater-start-btn').listeners.click();
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await tick(); await tick();
  const startRequest = requests.find(request => request.url.includes('/session/start'));
  assert.ok(startRequest, '最新绑定重载完成后应能开演');
  assert.equal(JSON.parse(startRequest.options.body).character_id, 'cast_c',
    '开演请求必须带最新绑定对应的当前角色');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_RETRY_AFTER_SWITCH_RECOVERS_THE_INVALIDATED_VIEW_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  // 首次开关读取失败：页面进入「选角设置读取失败，请重试」，列表按未确认绑定加载。
  const firstStateIndex = requests.findIndex(request => /\/cast\/state$/.test(request.url));
  assert.ok(firstStateIndex >= 0, '首次应先读取选角开关');
  const [firstState] = requests.splice(firstStateIndex, 1);
  firstState.resolve({ status: 500, ok: false, json: async () => ({ ok: false, reason: 'numeric_cast_state_unavailable' }) });
  for (let i = 0; i < 6; i += 1) await tick();
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: false, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  assert.equal(element('#theater-cast-retry-btn').hidden, false, '开关读取失败应显示页内选角重试');

  // 另一窗口切换当前角色：本页作废视图，并发出读取 A。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(requests.filter(request => /\/cast\/state$/.test(request.url)).length, 1,
    '角色切换应发出一次开关读取');
  const [readA] = requests.splice(requests.findIndex(request => /\/cast\/state$/.test(request.url)), 1);

  // 玩家紧接着点页内重试：发出读取 B，B 先于 A 落地。
  element('#theater-cast-retry-btn').listeners.click();
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(requests.filter(request => /\/cast\/state$/.test(request.url)).length, 1,
    '页内重试应再发出一次开关读取');
  const [readB] = requests.splice(requests.findIndex(request => /\/cast\/state$/.test(request.url)), 1);
  readB.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: false, character_id: '' }) });
  for (let i = 0; i < 6; i += 1) await tick();
  readA.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: false, character_id: '' }) });
  for (let i = 0; i < 10; i += 1) await tick();

  // 绑定未变的读取落地后，被作废的视图必须由这次重试重载，否则开演与选角入口一直锁着。
  assert.equal(requests.filter(request => /\/stories/.test(request.url)).length, 1,
    '重试落地后必须按确认绑定重载一次列表');
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(element('#theater-start-btn').disabled, false, '重载完成后开演入口应可用');
  assert.equal(element('#theater-cast-toggle').disabled, false, '重载完成后选角开关应可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_OTHER_STORY_PENDING_RECEIPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
  });
  const archivesA = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await tick(); await tick();
  assert.equal(toggle.disabled, true, '当前剧本 A 有正式结束回执时选角控件应锁定');
  const cards = element('#theater-story-list').children;
  assert.equal(cards.length, 2, '列表应仍可切换剧本');
  // 档案列表尚未返回、询问弹窗尚未出现时切到没有活动场次的 B。
  cards[1].listeners.click();
  await resolveRequest(archivesA, 200, { ok: true, archives: [] });
  const activeB = await waitFor(/\/session\/active\?story_id=story_b&character_id=cast_b$/);
  await resolveRequest(activeB, 404, { ok: false, reason: 'numeric_session_not_found' });
  await drain(/\/memory\/archives\?story_id=story_b&character_id=cast_b$/, { ok: true, archives: [] });
  await tick(); await tick();
  assert.equal(toggle.disabled, false, 'B 没有待处理回执，选角开关不得被 A 的回执锁住');
  assert.equal(select.disabled, false, 'B 没有待处理回执，选角下拉不得被 A 的回执锁住');
  assert.equal(requests.some(r => /\/session\/archive/.test(r.url)), false, '切到 B 不得发送归档或跳过请求');
  // 重新打开 A：仍应读回正式回执并询问是否写入记忆。
  cards[0].listeners.click();
  const activeA = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(activeA, 200, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
  });
  await drain(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await tick(); await tick();
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/, '重新打开 A 仍应询问是否写入记忆');
  assert.equal(toggle.disabled, true, '回到 A 后正式回执重新锁住控件');
  assert.equal(requests.some(r => /\/session\/archive/.test(r.url)), false, '玩家未处理前不得发送归档或跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_OLD_BINDING_LIST_FAILURE_RECOVERS_CONFIRMED_BINDING_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  const oldList = await waitFor(/\/stories$/);
  await resolveRequest(oldList, 503, { ok: false, reason: 'stories_unavailable' });
  const newList = await waitFor(/\/stories\?character_id=cast_b$/);
  assert.equal(element('#theater-cast-error').hidden, true, '旧绑定列表失败不得发布成错误');
  await resolveRequest(newList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  assert.equal(element('#theater-cast-error').hidden, true, '按已确认绑定重读成功后不得残留错误');
  assert.equal(element('#theater-cast-retry-btn').hidden, true, '自动恢复后不应显示页内重试');
  assert.equal(element('#theater-start-btn').disabled, false, '按已确认绑定重读列表后开演入口应可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_LIST_FAILURE_BEFORE_BINDING_CONFIRM_RECOVERS_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  const oldList = await waitFor(/\/stories$/);
  await resolveRequest(oldList, 503, { ok: false, reason: 'stories_unavailable' });
  await tick(); await tick();
  assert.equal(element('#theater-cast-error').hidden, false, '首次列表先失败时先显示页内重试');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  const newList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(newList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  assert.equal(element('#theater-cast-error').hidden, true, '绑定确认后自动重读成功应隐藏错误');
  assert.equal(element('#theater-cast-retry-btn').hidden, true, '自动恢复后不应显示页内重试');
  assert.equal(element('#theater-start-btn').disabled, false, '按已确认绑定重读列表后开演入口应可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SESSION_LOADING_LOCKS_CONTROLS_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  await tick(); await tick();
  assert.equal(toggle.disabled, false, '进度确认后选角开关应可用（场景前提）');
  assert.equal(select.disabled, false, '进度确认后选角下拉应可用（场景前提）');
  let releaseTransition;
  window.NekoUI = {
    waitTransition: () => new Promise(resolve => { releaseTransition = resolve; }),
  };
  const cards = element('#theater-story-list').children;
  assert.equal(cards.length, 2);
  cards[1].listeners.click();
  const activeB = await waitFor(/\/session\/active\?story_id=story_b&character_id=cast_b$/);
  await tick(); await tick();
  assert.equal(typeof releaseTransition, 'function', '切剧应等待详情淡出动画（场景前提）');
  assert.equal(toggle.disabled, true, '切剧一开始（详情淡出尚未结束）选角开关就应锁定');
  assert.equal(select.disabled, true, '切剧一开始（详情淡出尚未结束）登台角色下拉就应锁定');
  toggle.checked = false;
  toggle.listeners.change.call(toggle);
  select.value = 'cast_c';
  select.listeners.change.call(select);
  for (let i = 0; i < 4; i += 1) await tick();
  assert.equal(
    requests.some(request => /\/cast\/options$/.test(request.url)
      && request.options && request.options.method === 'POST'),
    false,
    '详情淡出期间不得提交选角设置',
  );
  releaseTransition();
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(toggle.disabled, true, '详情淡出结束但进度仍在读取时选角开关应保持锁定');
  assert.equal(select.disabled, true, '详情淡出结束但进度仍在读取时登台角色下拉应保持锁定');
  await resolveRequest(activeB, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_b&character_id=cast_b$/, { ok: true, archives: [] });
  await tick(); await tick();
  assert.equal(toggle.disabled, false, '进度确认后选角开关应解锁');
  assert.equal(select.disabled, false, '进度确认后选角下拉应解锁');
  assert.equal(toggle.checked, true, '被拦截的开关操作不得改变已确认状态');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SESSION_STATUS_UNKNOWN_LOCKS_CONTROLS_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 8; i += 1) await tick();
  }
  const postedCastOptions = () => requests.some(request => /\/cast\/options$/.test(request.url)
    && request.options && request.options.method === 'POST');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '二号猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  assert.equal(toggle.disabled, false, '进度确认后选角开关应可用（场景前提）');
  assert.equal(select.disabled, false, '进度确认后选角下拉应可用（场景前提）');
  const cards = element('#theater-story-list').children;
  assert.equal(cards.length, 1);

  // 网络异常：读取失败不能被当成“确认没有活动会话”，选角控件必须保持锁定。
  cards[0].listeners.click();
  const networkFailure = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  networkFailure.resolve(Promise.reject(new Error('network down')));
  await settle();
  assert.equal(toggle.disabled, true, '活动会话读取网络失败后选角开关应保持锁定');
  assert.equal(select.disabled, true, '活动会话读取网络失败后登台角色下拉应保持锁定');
  toggle.checked = false;
  toggle.listeners.change.call(toggle);
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await settle();
  assert.equal(postedCastOptions(), false, '会话状态未知时不得提交选角设置');

  // 503 同样代表读取失败，直到成功读到会话状态前不能解锁或保存。
  cards[0].listeners.click();
  const serviceFailure = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(serviceFailure, 503, { ok: false, reason: 'numeric_session_unavailable' });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  assert.equal(toggle.disabled, true, '活动会话读取 503 后选角开关应保持锁定');
  assert.equal(select.disabled, true, '活动会话读取 503 后登台角色下拉应保持锁定');
  toggle.checked = false;
  toggle.listeners.change.call(toggle);
  await settle();
  assert.equal(postedCastOptions(), false, '503 后会话状态仍未知，不得提交选角设置');

  // 成功读取（明确没有活动会话）后才解除未知状态并恢复控件。
  cards[0].listeners.click();
  const recovered = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(recovered, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await tick(); await tick();
  assert.equal(toggle.disabled, false, '成功读取活动会话后选角开关应解锁');
  assert.equal(select.disabled, false, '成功读取活动会话后登台角色下拉应解锁');
  assert.equal(toggle.checked, true, '被拦截的开关操作不得改变已确认状态');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CONFLICT_RELOADS_CONFIRMED_BINDING_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 8; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '二号猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  await settle();
  assert.equal(toggle.disabled, false, '初始绑定确认后选角开关应可用（场景前提）');
  assert.equal(toggle.checked, true, '初始绑定应为已开启（场景前提）');

  // 另一窗口关闭选角：本页旧 character_id 请求 /session/active 得到 409，应重读选角设置并按确认后的角色恢复。
  element('#theater-story-list').children[0].listeners.click();
  const conflicted = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(conflicted, 409, { ok: false, reason: 'catgirl_changed_requires_new_session' });
  const reloadedState = await waitFor(/\/cast\/state$/);
  await resolveRequest(reloadedState, 200, { ok: true, enabled: false, character_id: '' });
  assert.equal(toggle.disabled, true, '重读绑定后、列表确认前控件应保持锁定');
  const reloadedList = await waitFor(/\/stories$/);
  await resolveRequest(reloadedList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  const activeRetry = await waitFor(/\/session\/active\?story_id=story_a$/);
  await resolveRequest(activeRetry, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  assert.equal(toggle.disabled, false, '按确认后的关闭状态恢复后选角开关应解锁');
  assert.equal(toggle.checked, false, '选角开关应反映另一窗口关闭后的服务端状态');
  assert.equal(select.hidden, true, '选角关闭后角色下拉应隐藏');
  assert.equal(element('#theater-cast-error').hidden, true, '恢复成功后不应保留错误提示');
  assert.equal(element('#theater-cast-retry-btn').hidden, true, '恢复成功后不应显示重试按钮');
  assert.equal(requests.some(request => /character_id=cast_b/.test(request.url)), false, '恢复后不应继续保留旧角色请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CONFLICT_READ_FAILURE_KEEPS_RETRY_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 8; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  await settle();

  element('#theater-story-list').children[0].listeners.click();
  const conflicted = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(conflicted, 409, { ok: false, reason: 'catgirl_changed_requires_new_session' });
  const failedReload = await waitFor(/\/cast\/state$/);
  await resolveRequest(failedReload, 503, { ok: false, reason: 'numeric_cast_state_unavailable' });
  await settle();
  assert.equal(toggle.disabled, true, '选角设置重读失败时会话状态未知，开关应保持锁定');
  assert.equal(select.disabled, true, '选角设置重读失败时会话状态未知，角色下拉应保持锁定');
  const retry = element('#theater-cast-retry-btn');
  assert.equal(retry.hidden, false, '选角设置重读失败应显示页内重试按钮');
  assert.equal(retry.disabled, false, '页内重试按钮应可点击');

  retry.listeners.click.call(retry);
  const retriedState = await waitFor(/\/cast\/state$/);
  await resolveRequest(retriedState, 200, { ok: true, enabled: false, character_id: '' });
  const reloadedList = await waitFor(/\/stories$/);
  await resolveRequest(reloadedList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  const activeRetry = await waitFor(/\/session\/active\?story_id=story_a$/);
  await resolveRequest(activeRetry, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  assert.equal(toggle.disabled, false, '页内重试成功后选角开关应解锁');
  assert.equal(toggle.checked, false, '页内重试应恢复为服务端确认的关闭状态');
  assert.equal(retry.hidden, true, '页内重试成功后重试按钮应隐藏');
  assert.equal(requests.some(request => /character_id=cast_b/.test(request.url)), false, '恢复后不应继续保留旧角色请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SESSION_UNKNOWN_CLEARS_AFTER_START_AND_END_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 8; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  const start = element('#theater-start-btn');
  await settle();

  // 先让 /session/active 读取失败，进入“会话状态未知”锁定。
  element('#theater-story-list').children[0].listeners.click();
  const failedActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(failedActive, 503, { ok: false, reason: 'numeric_session_unavailable' });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  assert.equal(toggle.disabled, true, '会话状态未知时选角开关应锁定（场景前提）');
  assert.equal(toggle.checked, true, '被拦截的开关操作不得改变已确认状态（场景前提）');

  // 开始入口成功确认活动会话：应清除未知标志，而不是让标志永久残留。
  start.listeners.click();
  const startActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(startActive, 200, { ok: true, session: null });
  const started = await waitFor(/\/session\/start\?claim_activity=false$/);
  assert.equal(started.options.method, 'POST');
  await resolveRequest(started, 200, { ok: true, session: {
    session_id: 'session_live', status: 'active', revision: 0, lifecycle_revision: 0, continuation_allowed: true,
  }, token_usage: null });
  await settle();
  assert.equal(element('#theater-end-btn').hidden, false, '开始成功后应显示结束入口');
  assert.equal(toggle.disabled, true, '活动会话期间选角开关保持锁定（场景前提）');

  // 结束入口成功确认已结束会话后，选角控件必须解锁，不能残留“会话状态未知”。
  element('#theater-end-btn').listeners.click();
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '结束确认框应弹出');
  element('#theater-modal-confirm').listeners.click();
  const ended = await waitFor(/\/session\/end$/);
  assert.equal(ended.options.method, 'POST');
  await resolveRequest(ended, 200, { ok: true, session: {
    session_id: 'session_live', status: 'ended', ended_reason: 'completed', revision: 1, lifecycle_revision: 1,
  }, end_receipt_id: '', archive_status: 'skipped' });
  await settle();
  assert.equal(toggle.disabled, false, '成功确认结束会话后应清除会话状态未知锁定');
  assert.equal(select.disabled, false, '成功确认结束会话后选角下拉应解锁');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CONFLICT_MEMORY_ONLY_SWITCH_STILL_RELOADS_BINDING_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 8; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_b', title: 'Story B Memory', revision: 1, memory_only: true, display_intro: {} },
  ] });
  const cards = element('#theater-story-list').children;
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  await settle();

  // 触发选角冲突，让 loadCastOptions() 挂在 /cast/state 上。
  cards[0].listeners.click();
  const conflicted = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(conflicted, 409, { ok: false, reason: 'catgirl_changed_requires_new_session' });
  const pendingCastState = await waitFor(/\/cast\/state$/);

  // 等待期间玩家切到仅保留记忆的剧本：它不会请求 /session/active，不能在重读后被落在旧列表中。
  cards[1].listeners.click();
  await settle();
  assert.equal(cards[1].getAttribute('aria-selected'), 'true', '等待期间应已选中仅保留记忆的剧本（场景前提）');
  await resolveRequest(pendingCastState, 200, { ok: true, enabled: false, character_id: '' });

  // 绑定变化后的列表重载与旧选剧请求是否过期分开处理，并保留玩家新选的 B。
  const reloadedList = await waitFor(/\/stories$/);
  await resolveRequest(reloadedList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  const activeAfterReload = await waitFor(/\/session\/active\?story_id=story_a$/);
  await resolveRequest(activeAfterReload, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_b', title: 'Story B Memory', revision: 1, memory_only: true, display_intro: {} },
  ] });
  await settle();
  const reloadedCards = element('#theater-story-list').children;
  const memoryStory = reloadedCards.find(card => card.dataset.storyId === 'story_b');
  assert.ok(memoryStory, '重载后应重新从当前 DOM 找到记忆列表返回的 story_b');
  assert.equal(memoryStory.getAttribute('aria-selected'), 'true', '保留的剧本应保持选中');
  assert.equal(requests.some(request => /\/session\/active\?story_id=story_b/.test(request.url)), false, '仅保留记忆的剧本不应请求 /session/active');
  assert.equal(toggle.disabled, false, '按确认后的绑定重载列表后选角开关应解锁');
  assert.equal(toggle.checked, false, '选角开关应反映服务端确认的关闭状态');
  assert.equal(select.hidden, true, '选角关闭后角色下拉应隐藏');
  assert.equal(element('#theater-forget-memory-btn').disabled, false, '绑定恢复后遗忘入口应可用');
  assert.equal(element('#theater-cast-error').hidden, true, '恢复成功后不应保留错误提示');
  assert.equal(element('#theater-cast-retry-btn').hidden, true, '恢复成功后不应显示重试按钮');
  assert.equal(requests.some(request => /character_id=cast_b/.test(request.url)), false, '恢复后不应继续保留旧角色请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CONFLICT_IMPORT_LIST_IN_FLIGHT_REBINDS_AND_KEEPS_SELECTION_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 20; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 8; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();

  element('#theater-story-list').children[0].listeners.click();
  const conflicted = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(conflicted, 409, { ok: false, reason: 'catgirl_changed_requires_new_session' });
  const pendingCastState = await waitFor(/\/cast\/state$/);

  // 冲突核对期间导入新剧本，导入发出的列表请求仍在途：恢复流程不能另发列表请求覆盖它。
  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const importList = await waitFor(/\/stories\?character_id=cast_b$/);

  await resolveRequest(pendingCastState, 200, { ok: true, enabled: false, character_id: '' });
  await settle();
  assert.equal(requests.some(request => request.url.endsWith('/theater-numeric/stories')), false,
    '在途导入列表请求存在时，冲突恢复不应另发列表请求取代它');
  assert.doesNotMatch(element('#theater-session-hint').textContent, /正在读取演绎进度/,
    '把列表重读交给在途导入请求后应清理旧进度读取的加载态');

  await resolveRequest(importList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  const reboundList = await waitFor(/\/theater-numeric\/stories$/);
  await resolveRequest(reboundList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  const activeImported = await waitFor(/\/session\/active\?story_id=story_new$/);
  await resolveRequest(activeImported, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_new$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  const cards = element('#theater-story-list').children;
  const imported = cards.find(card => card.dataset.storyId === 'story_new');
  assert.ok(imported, '按新绑定重载后应显示导入的新剧本');
  assert.equal(imported.getAttribute('aria-selected'), 'true', '导入列表重读后应保留导入剧本选择');
  assert.match(element('#theater-inline-feedback').textContent, /导入成功/, '导入应提示成功');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CONFLICT_IMPORT_LIST_FAILURE_RELEASES_OLD_SESSION_LOADING_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 20; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();

  element('#theater-story-list').children[0].listeners.click();
  const conflicted = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(conflicted, 409, { ok: false, reason: 'catgirl_changed_requires_new_session' });
  const pendingCastState = await waitFor(/\/cast\/state$/);

  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const importList = await waitFor(/\/stories\?character_id=cast_b$/);

  await resolveRequest(pendingCastState, 200, { ok: true, enabled: false, character_id: '' });
  await settle();
  assert.doesNotMatch(element('#theater-session-hint').textContent, /正在读取演绎进度/,
    '把列表重读交给在途导入请求后应清理旧进度读取的加载态');

  // 旧导入列表返回后按新绑定重读仍失败：不能残留旧进度读取的加载态把页面永久锁住。
  await resolveRequest(importList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  const reboundList = await waitFor(/\/theater-numeric\/stories$/);
  await resolveRequest(reboundList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  assert.doesNotMatch(element('#theater-session-hint').textContent, /正在读取演绎进度/,
    '新绑定列表读取失败后不得残留旧进度读取的加载态');
  const feedback = element('#theater-inline-feedback');
  assert.equal(feedback.hidden, false, '导入成功但列表刷新失败时应显示错误反馈');
  assert.match(feedback.textContent, /剧本已导入/, 'POST 已成功时应告诉玩家剧本已经导入');
  assert.doesNotMatch(feedback.textContent, /格式未通过/, '列表刷新失败不得误报剧本格式无效');
  const retry = element('#theater-cast-retry-btn');
  assert.equal(retry.hidden, false, '新绑定列表读取失败后应保留列表重试入口');
  assert.equal(retry.disabled, false, '导入收尾后列表重试入口应可点击');
  assert.equal(element('#theater-start-btn').disabled, true, '新绑定列表尚未就绪时开始按钮应保持停用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CONFLICT_RETRY_SAME_BINDING_REREADS_SESSION_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 20; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 8; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  await settle();

  element('#theater-story-list').children[0].listeners.click();
  const conflicted = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(conflicted, 409, { ok: false, reason: 'catgirl_changed_requires_new_session' });
  const failedReload = await waitFor(/\/cast\/state$/);
  await resolveRequest(failedReload, 503, { ok: false, reason: 'numeric_cast_state_unavailable' });
  await settle();
  assert.equal(toggle.disabled, true, '选角设置重读失败后会话状态未知且控件锁定（场景前提）');
  const retry = element('#theater-cast-retry-btn');
  assert.equal(retry.hidden, false, '应提供重试入口（场景前提）');

  // 另一窗口选回同一绑定后重试：设置读取成功但绑定未变，仍必须重读当前剧本会话以解除未知锁。
  retry.listeners.click.call(retry);
  const retriedState = await waitFor(/\/cast\/state$/);
  await resolveRequest(retriedState, 200, { ok: true, enabled: true, character_id: 'cast_b' });
  const retriedOptions = await waitFor(/\/cast\/options$/);
  await resolveRequest(retriedOptions, 200, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  const activeRetry = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(activeRetry, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await settle();
  assert.equal(toggle.disabled, false, '绑定未变的重试确认会话后选角开关应解锁');
  assert.equal(select.disabled, false, '绑定未变的重试确认会话后选角下拉应解锁');
  assert.equal(retry.hidden, true, '重试成功后重试按钮应隐藏');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CONFLICT_RETRY_BUSY_DELETE_DEFERS_SESSION_REREAD_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 20; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  const retry = element('#theater-cast-retry-btn');
  await settle();

  element('#theater-story-list').children[0].listeners.click();
  const conflicted = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(conflicted, 409, { ok: false, reason: 'catgirl_changed_requires_new_session' });
  const failedReload = await waitFor(/\/cast\/state$/);
  await resolveRequest(failedReload, 503, { ok: false, reason: 'numeric_cast_state_unavailable' });
  await settle();
  assert.equal(retry.hidden, false, '选角设置重读失败后应提供重试入口（场景前提）');

  // 点击重试后、设置请求返回前打开删除确认框，让删除流程占用忙碌状态。
  retry.listeners.click.call(retry);
  const retriedState = await waitFor(/\/cast\/state$/);
  element('#theater-delete-btn').listeners.click();
  const preview = await waitFor(/\/packages\/story_a\/delete-preview$/);
  await resolveRequest(preview, 200, { ok: true, active_catgirl_names: [] });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '删除确认框应打开并保持忙碌（场景前提）');

  // 忙碌期间重试确认原绑定：不得调用会被 busy 拦下的 selectStory，也不能丢掉恢复需求。
  await resolveRequest(retriedState, 200, { ok: true, enabled: true, character_id: 'cast_b' });
  const retriedRoster = await waitFor(/\/cast\/options$/);
  await resolveRequest(retriedRoster, 200, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await settle();
  assert.equal(requests.some(request => /\/session\/active\?story_id=story_a&character_id=cast_b$/.test(request.url)), false,
    '删除流程忙碌期间核对确认原绑定后不应直接发起被拦截的进度读取');

  // 取消删除解除忙碌后，应按仍匹配的角色与剧本自动补读进度。
  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  const resumedActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(resumedActive, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await settle();
  assert.equal(element('#theater-modal').hidden, true, '取消删除后确认框应关闭');
  assert.equal(toggle.disabled, false, '解除忙碌后补读进度成功应解锁选角开关');
  assert.equal(select.disabled, false, '解除忙碌后补读进度成功应解锁选角下拉');
  assert.equal(retry.hidden, true, '恢复进度后重试按钮应隐藏');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_OLD_ARCHIVE_VERIFY_STALE_SELECTION_KEEPS_UNKNOWN_LOCK_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');

  const archive = await waitFor(/\/session\/archive$/);
  assert.equal(JSON.parse(archive.options.body).end_receipt_id, 'receipt_old', '应补发旧回执的冷档');
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  // 旧档发布后的核对还在途时，玩家再次选择同一剧本，且新进度读取失败进入未知锁。
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const freshActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  freshActive.resolve(Promise.reject(new Error('network down')));
  await settle();
  assert.equal(toggle.disabled, true, '较新的进度读取失败后选角控件应保持未知锁（场景前提）');

  // 旧核对返回旧会话快照：可以结算旧档，但不得采用旧快照或解除较新的未知锁。
  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  const archivesRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  archivesRefresh.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [] }) });
  await settle();
  assert.equal(toggle.disabled, true, '旧档核对不得解除较新的会话未知锁');
  assert.equal(select.disabled, true, '旧档核对不得解锁较新的会话未知锁');
  assert.equal(element('#theater-inline-feedback').hidden, false,
    '旧档静默刷新不得隐藏较新的进度读取错误');
  assert.match(element('#theater-inline-feedback').textContent, /演绎进度读取失败/,
    '旧档清理不得用保存成功提示覆盖较新的进度读取错误');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下/,
    '较新演绎尚未核对时不得显示通用保存成功提示');

  // 旧回执应已清理；再补一次成功的进度读取，未知锁解除后不应再被已发布旧回执锁住。
  const cardAgain = element('#theater-story-list').children[0];
  cardAgain.listeners.click();
  const recoveredActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  recoveredActive.resolve({ status: 200, ok: true, json: async () => ({ ok: true, session: null }) });
  const recoveredArchives = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  recoveredArchives.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [] }) });
  await settle();
  assert.equal(toggle.disabled, false, '成功读取进度后选角开关应解锁，不得被已发布旧回执残留锁住');
  assert.equal(select.disabled, false, '成功读取进度后选角下拉应解锁，不得被已发布旧回执残留锁住');
  assert.equal(element('#theater-start-btn').disabled, false, '成功读取进度后开始按钮应恢复可用');
  assert.equal(requests.some(request => /\/session\/active\?story_id=story_a&character_id=cast_b$/.test(request.url)), false,
    '旧档结算后不应留下待处理的会话核对请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_DURING_SAVE_REREAD_DEFERS_LIST_RELOAD_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  // 保存结果不明时，首次补读设置返回前切换角色：必须进入延后分支，不能用未确认的乐观值请求列表。
  const isSave = request => /\/cast\/options$/.test(request.url) && request.options.method === 'POST';
  const isState = request => /\/cast\/state$/.test(request.url);
  select.value = 'cast_c';
  select.listeners.change.call(select);
  for (let i = 0; i < 8 && !requests.some(isSave); i += 1) await tick();
  const saveIndex = requests.findIndex(isSave);
  assert.ok(saveIndex >= 0, '应当发出保存请求');
  const [save] = requests.splice(saveIndex, 1);
  save.resolve(Promise.reject(new Error('network down')));
  for (let i = 0; i < 8 && !requests.some(isState); i += 1) await tick();
  assert.ok(requests.some(isState), '保存结果不明时应先补读选角设置');
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick(); await tick();
  assert.equal(
    requests.some(request => /character_id=cast_c/.test(request.url)),
    false,
    '首次核对期间切换角色不得以未确认的乐观登台角色请求列表或会话',
  );
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_DURING_SAVE_VERIFY_REREADS_NEW_EPOCH_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  async function waitFor(pattern) {
    const matches = typeof pattern === 'function' ? pattern : request => pattern.test(request.url);
    for (let i = 0; i < 20; i += 1) {
      const index = requests.findIndex(matches);
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  const isSave = request => /\/cast\/options$/.test(request.url) && request.options.method === 'POST';
  const isState = request => /\/cast\/state$/.test(request.url);
  select.value = 'cast_c';
  select.listeners.change.call(select);
  const save = await waitFor(isSave);
  save.resolve(Promise.reject(new Error('network down')));
  const firstVerify = await waitFor(isState);

  // 首次核对读取在旧角色世代发出；期间切换角色使其失效。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await settle();
  assert.equal(requests.some(request => /character_id=cast_c/.test(request.url)), false,
    '切换角色后首次核对返回前不得按未确认的乐观绑定请求列表或会话');

  // 旧世代读取失效后，核对助手应先在新世代自动补读，而不是直接弹出重试核对框。
  await resolveRequest(firstVerify, 200, { ok: true, enabled: true, character_id: 'cast_b' });
  const secondVerify = await waitFor(isState);
  assert.equal(element('#theater-modal').hidden, true, '自动补读完成前不应弹出核对重试框');
  await resolveRequest(secondVerify, 200, { ok: true, enabled: true, character_id: 'cast_c' });
  const roster = await waitFor(/\/cast\/options$/);
  await resolveRequest(roster, 200, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  await settle();

  const reloadedList = await waitFor(/\/stories\?character_id=cast_c$/);
  await resolveRequest(reloadedList, 200, { ok: true, character_id: 'cast_c', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  const active = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_c$/);
  await resolveRequest(active, 200, { ok: true, session: null });
  const archives = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_c$/);
  await resolveRequest(archives, 200, { ok: true, archives: [] });
  const memoryStories = await waitFor(/\/memory\/stories\?character_id=cast_c$/);
  await resolveRequest(memoryStories, 200, { ok: true, character_id: 'cast_c', stories: [] });
  await settle();
  assert.equal(element('#theater-modal').hidden, true, '新世代核对确认提交值后不应再显示核对重试框');
  assert.equal(select.value, 'cast_c', '新世代确认的登台角色应落到下拉框');
  assert.equal(element('#theater-cast-toggle').disabled, false, '新世代核对完成并重载后选角开关应解锁');

  // 恢复的不只是控件显示：开演请求必须带已确认的登台绑定，而不是服务端回显的其他角色。
  element('#theater-start-btn').listeners.click();
  const startActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_c$/);
  await resolveRequest(startActive, 200, { ok: true, session: null });
  await settle();
  const startRequest = await waitFor(request => /\/session\/start/.test(request.url));
  assert.equal(JSON.parse(startRequest.options.body).character_id, 'cast_c',
    '重新读取恢复的应是已确认的登台绑定，开演请求不得带别的角色');
  await resolveRequest(startRequest, 200, { ok: false, reason: 'start_failed' });
  await settle();
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_IMPORT_LIST_IN_FLIGHT_SURVIVES_INIT_BINDING_RECOVERY_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 12; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  window.location.search = '?story_id=story_a';
  docListeners.DOMContentLoaded();
  const castState = await waitFor(/\/cast\/state$/);
  const initialList = await waitFor(/\/stories$/);
  await resolveRequest(initialList, 503, { ok: false, reason: 'stories_unavailable' });
  await tick(); await tick();
  assert.equal(element('#theater-cast-error').hidden, false, '首次列表失败应先显示页内重试（场景前提）');
  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const importList = await waitFor(/\/stories$/);
  await resolveRequest(castState, 200, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  for (let i = 0; i < 8; i += 1) await tick();
  assert.equal(
    requests.some(request => /\/stories\?character_id=cast_b$/.test(request.url)),
    false,
    '导入的列表请求在途时，初始化恢复不得抢先替换它',
  );
  await resolveRequest(importList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  const reboundList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(reboundList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_new&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_new&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await tick(); await tick();
  const cards = element('#theater-story-list').children;
  assert.equal(cards.length, 2, '按新绑定重读后应显示导入的完整列表');
  const imported = cards.find(card => card.dataset.storyId === 'story_new');
  assert.ok(imported, '导入的新剧本应保留在列表中');
  assert.equal(imported.getAttribute('aria-selected'), 'true',
    '返回列表后应保持导入选择的 Story New，不得退回 URL 中的 Story A');
  assert.match(element('#theater-inline-feedback').textContent, /导入成功/, '导入应提示成功');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SUPERSEDED_INITIAL_LIST_DOES_NOT_LOCK_BINDING_AFTER_IMPORT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 20; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  const castState = await waitFor(/\/cast\/state$/);
  const initialList = await waitFor(/\/stories$/);
  await resolveRequest(castState, 200, { ok: true, enabled: true, character_id: 'cast_b' });
  const options = await waitFor(/\/cast\/options$/);
  await resolveRequest(options, 200, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await settle();
  assert.equal(requests.some(request => /\/stories\?/.test(request.url)), false,
    '初始列表仍在途时，初始化应由它接手重读（场景前提）');

  // 初始 A 列表仍未返回时导入新剧本：导入按确认后的 B 发出新列表并先完成。
  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const importList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(importList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  const active = await waitFor(/\/session\/active\?story_id=story_new&character_id=cast_b$/);
  await resolveRequest(active, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_new&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();

  assert.equal(element('#theater-cast-toggle').disabled, false,
    '被更新列表取代的初始请求仍在途时不应锁住选角开关');
  assert.equal(element('#theater-start-btn').disabled, false,
    '被更新列表取代的初始请求仍在途时不应锁住开始按钮');
  const imported = element('#theater-story-list').children.find(card => card.dataset.storyId === 'story_new');
  assert.ok(imported, '应显示导入的新剧本（场景前提）');
  assert.equal(imported.getAttribute('aria-selected'), 'true', '应保持导入剧本选中（场景前提）');
  assert.match(element('#theater-inline-feedback').textContent, /导入成功/, '导入应提示成功（场景前提）');

  // 旧 A 请求最终返回：结果会被列表世代检查丢弃，也不得让控件重新锁住或覆盖导入选择。
  await resolveRequest(initialList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false, '旧列表晚归后选角开关仍应可用');
  assert.equal(element('#theater-start-btn').disabled, false, '旧列表晚归后开始按钮仍应可用');
  const importedAfter = element('#theater-story-list').children.find(card => card.dataset.storyId === 'story_new');
  assert.ok(importedAfter, '旧列表不得覆盖导入后的列表');
  assert.equal(importedAfter.getAttribute('aria-selected'), 'true', '旧列表晚归不得覆盖导入选择');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CONFLICT_IMPORT_HANDOFF_ENDS_DETAIL_LEAVING_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: {
    session_id: 'session_a', status: 'active', revision: 2, lifecycle_revision: 2, continuation_allowed: true,
  } });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();

  let releaseLeave;
  window.NekoUI = { waitTransition: () => new Promise(resolve => { releaseLeave = resolve; }) };
  const detail = element('#theater-detail-content');
  const cards = element('#theater-story-list').children;
  cards[1].listeners.click();
  assert.equal(detail.inert, true, '切到 B 时详情淡出应先处于不可操作状态（场景前提）');
  assert.ok(releaseLeave, '切剧应等待详情退场过渡（场景前提）');
  const conflicted = await waitFor(/\/session\/active\?story_id=story_b&character_id=cast_b$/);
  await resolveRequest(conflicted, 409, { ok: false, reason: 'catgirl_changed_requires_new_session' });
  assert.equal(detail.inert, true, '冲突处理等待退场时淡出尚未结束（场景前提）');
  releaseLeave();
  await settle();
  assert.equal(detail.inert, true, '409 抢在淡出回调前结算时，退场仍保持锁定（场景前提）');
  const pendingCastState = await waitFor(/\/cast\/state$/);

  // 核对选角期间导入新剧本，导入发出的列表请求仍在途。
  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const importList = await waitFor(/\/stories\?character_id=cast_b$/);

  // 绑定变为关闭：冲突恢复把列表重读交给在途导入列表，必须同时结束淡出并渲染不含旧会话的 B 详情。
  await resolveRequest(pendingCastState, 200, { ok: true, enabled: false, character_id: '' });
  await settle();
  assert.equal(detail.inert, false, '把列表重读交给在途请求时应结束详情淡出并解除 inert');
  assert.equal(element('#theater-detail-title').textContent, 'Story B', '应渲染玩家选择的 B 详情');
  assert.equal(element('#theater-end-btn').hidden, true, '交接后不得继续展示旧会话的结束入口');
  assert.equal(element('#theater-session-badge').textContent, '尚未开始', '交接后不得保留旧会话状态');

  // 新绑定列表读取继续失败：详情仍可见可操作，绑定相关操作保持停用并保留重试入口。
  await resolveRequest(importList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  const reboundList = await waitFor(/\/theater-numeric\/stories$/);
  await resolveRequest(reboundList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  assert.equal(detail.inert, false, '新绑定列表读取失败后详情区不得保持 inert');
  assert.equal(element('#theater-detail-title').textContent, 'Story B', '列表失败后仍应保留 B 详情');
  assert.equal(element('#theater-end-btn').hidden, true, '列表失败后不得恢复旧会话状态');
  assert.equal(element('#theater-cast-retry-btn').hidden, false, '新绑定列表失败后应保留重试入口');
  assert.equal(element('#theater-start-btn').disabled, true, '新绑定列表未就绪时开始按钮应保持停用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_OLD_ARCHIVE_STALE_VERIFY_KEEPS_CURRENT_ARCHIVE_REQUEST_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  // 旧档核对仍在途时，玩家再次选择同一剧本；新进度读取成功并发出自己的档案请求。
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const freshActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  freshActive.resolve({ status: 200, ok: true, json: async () => ({ ok: true, session: null }) });
  await settle();
  const freshArchives = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);

  // 旧核对返回旧快照：只清理旧回执，不得静默补读取代当前选剧仍在途的档案请求。
  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  assert.equal(
    requests.some(request => /\/memory\/archives\?story_id=story_a&character_id=cast_b$/.test(request.url)),
    false,
    '旧回执静默补读不得在当前选剧已读取档案时另发请求使其失效',
  );

  // 当前选剧的档案请求完成后应被采用，而不是被静默补读的世代递增丢弃。
  freshArchives.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [
    { session_id: 'session_fresh', revision: 7, episode_status: 'completed', pinned: false },
  ] }) });
  await settle();
  const rows = element('#theater-memory-list').children;
  assert.equal(rows.length, 1, '当前选剧的档案请求成功后应展示返回的档案');
  assert.match(rows[0].textContent, /已完成的演绎/, '当前选剧的档案请求成功后应展示返回的档案行');
  const archiveNodes = [];
  (function walk(node) {
    for (const child of node.children || []) {
      archiveNodes.push(child);
      walk(child);
    }
  })(rows[0]);
  const pin = archiveNodes.find(child => child.dataset && child.dataset.theaterPinSession);
  assert.ok(pin, '档案行应带有收藏操作');
  assert.equal(pin.dataset.theaterPinSession, 'session_fresh',
    '当前选剧的档案请求结果不得被旧回执静默刷新取代');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_IMPORT_LIST_FAILURE_OFFERS_LIST_RETRY_WITH_READY_BINDING_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();
  assert.equal(element('#theater-start-btn').disabled, false, '导入前绑定应已就绪（场景前提）');

  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const importList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(importList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();

  const retry = element('#theater-cast-retry-btn');
  assert.equal(retry.hidden, false, '导入成功但列表刷新失败时，即使绑定仍就绪也应显示列表重试入口');
  assert.equal(retry.disabled, false, '列表重试入口应可点击');
  assert.equal(element('#theater-cast-error').hidden, false, '列表重试入口应同时显示列表错误');
  assert.match(element('#theater-inline-feedback').textContent, /剧本已导入/, '应告知玩家导入已成功');
  assert.match(element('#theater-inline-feedback').textContent, /列表刷新失败/, '应告知玩家列表刷新失败、可重新加载');

  retry.listeners.click.call(retry);
  const retriedList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(retriedList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  const active = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(active, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();

  assert.equal(requests.some(request => /\/packages\/import$/.test(request.url)), false,
    '列表重试只读取列表，不得重复提交导入');
  assert.equal(retry.hidden, true, '列表重试成功后应隐藏重试入口');
  const cards = element('#theater-story-list').children;
  assert.ok(cards.some(card => card.dataset.storyId === 'story_new'), '列表重试后应显示导入的新剧本');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_IMPORT_LIST_FAILURE_ON_EMPTY_LIBRARY_KEEPS_FEEDBACK_VISIBLE_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  assert.equal(element('#theater-detail-content').hidden, true, '空剧本库中详情内容应保持隐藏（场景前提）');
  assert.equal(element('#theater-empty-state').hidden, false, '空剧本库中应显示空状态（场景前提）');

  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const importList = await waitFor(/\/stories$/);
  await resolveRequest(importList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();

  const feedback = element('#theater-inline-feedback');
  assert.equal(element('#theater-detail-content').hidden, true, '列表刷新失败后仍没有选中的剧本');
  assert.equal(feedback.hidden, false, '空剧本库中导入反馈也必须显示');
  assert.match(feedback.textContent, /剧本已导入/, '应告知玩家服务端已保存导入的剧本');
  assert.match(feedback.textContent, /列表刷新失败/, '应告知玩家列表刷新失败、可重新加载');
  const retry = element('#theater-cast-retry-btn');
  assert.equal(retry.hidden, false, '空剧本库列表刷新失败也应提供重试入口');
  assert.equal(retry.disabled, false, '空剧本库列表刷新失败时重试入口应可点击');

  retry.listeners.click.call(retry);
  const retriedList = await waitFor(/\/stories$/);
  await resolveRequest(retriedList, 200, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  const active = await waitFor(/\/session\/active\?story_id=story_new$/);
  await resolveRequest(active, 200, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_new$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  assert.equal(element('#theater-detail-title').textContent, 'Imported', '列表重试后应选中导入的剧本');
  assert.equal(element('#theater-detail-content').hidden, false, '列表重试成功后详情内容应显示');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_OLD_ARCHIVE_STALE_VERIFY_REREADS_FAILED_CURRENT_ARCHIVE_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  // 旧档核对仍在途时，玩家再次选择同一剧本，其档案请求随后失败。
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const freshActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(freshActive, 200, { ok: true, session: null });
  const freshArchives = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(freshArchives, 503, { ok: false, reason: 'archives_unavailable' });
  await settle();
  assert.match(element('#theater-inline-feedback').textContent, /档案列表读取失败/,
    '场景前提：当前选剧档案请求失败应显示档案列表读取错误，不能误报成演绎进度失败');

  // 旧核对随后返回旧快照：当前详情的档案请求已失败，必须静默补读，不能沿用失败记录跳过。
  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  const silentRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(silentRefresh, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  const rows = element('#theater-memory-list').children;
  assert.equal(rows.length, 1, '当前选剧档案读取失败后，旧核对返回应补读已发布的旧档');
  const archiveNodes = [];
  (function walk(node) {
    for (const child of node.children || []) {
      archiveNodes.push(child);
      walk(child);
    }
  })(rows[0]);
  const pin = archiveNodes.find(child => child.dataset && child.dataset.theaterPinSession);
  assert.ok(pin, '补读结果应显示档案行');
  assert.equal(pin.dataset.theaterPinSession, 'session_old', '补读结果应包含刚发布的旧档');
  assert.equal(element('#theater-inline-feedback').hidden, true,
    '进度已成功读取时，档案补读成功应清除先前的档案列表读取错误');
  assert.equal(element('#theater-selector-status').textContent, '就绪',
    '档案错误清除后状态应恢复就绪');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下/,
    '档案补读成功不是保存成功提示，不得显示“本次演绎已记下”');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_OLD_ARCHIVE_STALE_VERIFY_BOTH_FAILURES_KEEP_PROGRESS_ERROR_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  // 旧档核对仍在途时，玩家再次选择同一剧本；新进度与档案列表同时返回 503。
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const freshActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(freshActive, 503, { ok: false, reason: 'numeric_session_unavailable' });
  const freshArchives = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(freshArchives, 503, { ok: false, reason: 'archives_unavailable' });
  await settle();
  assert.match(element('#theater-inline-feedback').textContent, /演绎进度读取失败/,
    '进度与档案同时失败时，应显示进度读取错误，不能被档案列表错误覆盖');
  assert.equal(element('#theater-cast-toggle').disabled, true,
    '进度读取失败后选角开关应保持未知锁（场景前提）');
  assert.equal(element('#theater-cast-select').disabled, true,
    '进度读取失败后选角下拉应保持未知锁（场景前提）');

  // 旧核对随后返回旧快照：静默补读档案成功也不能把进度错误清掉或把状态改回就绪。
  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  const silentRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(silentRefresh, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  const rows = element('#theater-memory-list').children;
  assert.equal(rows.length, 1, '旧档静默补读成功后应显示档案行');
  assert.equal(element('#theater-cast-toggle').disabled, true,
    '旧档补读成功不得解除较新的进度未知锁');
  assert.equal(element('#theater-cast-select').disabled, true,
    '旧档补读成功不得解除较新的进度未知锁');
  assert.equal(element('#theater-inline-feedback').hidden, false,
    '旧档补读成功不得隐藏较新的进度读取错误');
  assert.match(element('#theater-inline-feedback').textContent, /演绎进度读取失败/,
    '旧档补读成功不得清除进度读取错误');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下/,
    '进度未知时不得显示保存成功提示');
  assert.equal(element('#theater-selector-status').textContent, '出错了',
    '档案补读成功不得把仍未知的进度状态改回就绪');

  // 重新选择并成功读取进度后，未知锁与错误提示都应恢复。
  const cardAgain = element('#theater-story-list').children[0];
  cardAgain.listeners.click();
  const recoveredActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(recoveredActive, 404, { ok: false, reason: 'numeric_session_not_found' });
  const recoveredArchives = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(recoveredArchives, 200, { ok: true, archives: [] });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false, '成功读取进度后选角开关应解锁');
  assert.equal(element('#theater-cast-select').disabled, false, '成功读取进度后选角下拉应解锁');
  assert.equal(element('#theater-inline-feedback').hidden, true, '成功读取进度与档案后错误提示应清除');
  assert.equal(element('#theater-selector-status').textContent, '就绪', '成功读取进度后状态应恢复就绪');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_OLD_ARCHIVE_STALE_VERIFY_KEEPS_ARCHIVE_REQUEST_AFTER_START_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  // 旧档核对仍在途时，玩家再次选择同一剧本；新进度为空，详情发出档案请求并开放“开始”。
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const freshActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(freshActive, 200, { ok: true, session: null });
  const freshArchives = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);

  // 点击“开始”推进选剧世代，但当前详情作用域和档案请求仍有效。
  const start = element('#theater-start-btn');
  assert.equal(start.disabled, false, '场景前提：新进度为空时开始按钮可用');
  start.listeners.click.call(start);
  const startActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  assert.equal(
    requests.some(request => /\/memory\/archives\?story_id=story_a&character_id=cast_b$/.test(request.url)),
    false,
    '开始操作只推进选剧世代，旧回执核对不得另发档案请求取代当前详情仍在途的请求',
  );

  freshArchives.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [
    { session_id: 'session_fresh', revision: 7, episode_status: 'completed', pinned: false },
  ] }) });
  await settle();
  const rows = element('#theater-memory-list').children;
  assert.equal(rows.length, 1, '开始后原档案请求应仍被采用并展示结果');
  const archiveNodes = [];
  (function walk(node) {
    for (const child of node.children || []) {
      archiveNodes.push(child);
      walk(child);
    }
  })(rows[0]);
  const pin = archiveNodes.find(child => child.dataset && child.dataset.theaterPinSession);
  assert.ok(pin, '档案行应带有收藏操作');
  assert.equal(pin.dataset.theaterPinSession, 'session_fresh', '开始操作不得丢弃当前详情的档案请求结果');

  startActive.resolve(Promise.reject(new Error('network down')));
  await settle();
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def _run_node(script: str) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    result = run_node_stdin(node, script, cwd=str(ROOT), capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, f"Node regression failed:\n{result.stdout}\n{result.stderr}"
    assert result.stdout == "ok", "async scenario did not complete"


def test_selector_casts_requests_to_the_remembered_character():
    _run_node(_OPTIONS_HARNESS + _CAST_START_SCENARIO)


def test_selector_returns_to_the_current_character_when_casting_is_switched_off():
    _run_node(_OPTIONS_HARNESS + _CAST_OFF_SCENARIO)


def test_selector_blocks_a_early_save_and_recovers_cast_options_after_a_read_failure():
    _run_node(_OPTIONS_HARNESS + _CAST_READ_FAILURE_RETRY_SCENARIO)


def test_selector_reloads_for_the_previous_character_when_the_save_fails():
    _run_node(_OPTIONS_HARNESS + _CAST_FAILED_SAVE_SCENARIO)


def test_selector_keeps_binding_dependent_actions_disabled_until_cast_options_are_confirmed():
    _run_node(_OPTIONS_HARNESS + _CAST_BINDING_PENDING_GATES_ACTIONS_SCENARIO)


_CAST_STATE_UNREADABLE_CURRENT_CHARACTER_PATH_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  function findPin(sessionId) {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset
      && child.dataset.theaterPinSession
      && child.dataset.theaterPinSession === sessionId);
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await resolveRequest(await waitFor(/\/cast\/state$/), 500, { ok: false, reason: 'numeric_cast_state_unavailable' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', ended_reason: 'user_exit', revision: 2 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [
    { session_id: 'old_session', revision: 3, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  const start = element('#theater-start-btn');
  const continueButton = element('#theater-continue-btn');
  const forget = element('#theater-forget-memory-btn');
  assert.equal(element('#theater-cast-error').hidden, false, '选角配置不可读仍应显示读取错误');
  assert.equal(toggle.disabled, true, '选角设置未确认时开关保持停用');
  assert.equal(select.disabled, true, '选角设置未确认时下拉保持停用');
  assert.equal(start.disabled, false, '服务端确认当前角色路径后开始按钮应恢复可用');
  assert.equal(continueButton.disabled, false, '服务端确认当前角色路径后继续按钮应恢复可用');
  assert.equal(forget.disabled, false, '服务端确认当前角色路径后遗忘按钮应恢复可用');
  const pin = findPin('old_session');
  assert.ok(pin, '场景前提：当前角色档案应显示收藏按钮');
  pin.listeners.click.call(pin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  await resolveRequest(pinRequest, 200, { ok: true });
  const refreshed = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(refreshed, 200, { ok: true, archives: [
    { session_id: 'old_session', revision: 3, episode_status: 'completed', pinned: true },
  ] });
  assert.equal(findPin('old_session').textContent, '取消收藏', '确认当前角色路径后收藏操作应可完成');
  assert.equal(toggle.disabled, true, '收藏完成也不得把未确认的选角设置当成可用');
  // 手动重试读取开关状态期间必须重新锁定绑定操作；再次明确失败后才恢复当前角色兜底。
  const castRetry = element('#theater-cast-retry-btn');
  assert.equal(castRetry.hidden, false, '选角配置不可读时应保留页内重试入口');
  castRetry.listeners.click.call(castRetry);
  const retryState = await waitFor(/\/cast\/state$/);
  assert.equal(start.disabled, true, '开关状态重读在途时开始按钮必须重新锁定');
  assert.equal(continueButton.disabled, true, '开关状态重读在途时继续按钮必须重新锁定');
  assert.equal(forget.disabled, true, '开关状态重读在途时遗忘按钮必须重新锁定');
  await resolveRequest(retryState, 500, { ok: false, reason: 'numeric_cast_state_unavailable' });
  assert.equal(start.disabled, false, '重读仍明确失败后当前角色路径应恢复可用');
  assert.equal(forget.disabled, false, '重读仍明确失败后当前角色路径遗忘入口应恢复可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_unreadable_cast_state_allows_only_confirmed_current_character_path():
    _run_node(_OPTIONS_HARNESS + _CAST_STATE_UNREADABLE_CURRENT_CHARACTER_PATH_SCENARIO)


_CAST_STATE_FAILURE_RESTORES_PENDING_ARCHIVE_PROMPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
  // 列表、结束回执和档案先返回，选角开关状态读取仍在途：此时不得提前询问归档。
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 1, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 1 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 1,
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  assert.equal(element('#theater-modal').hidden, true, '选角状态读取未完成前不得弹出归档询问');
  assert.equal(element('#theater-start-btn').disabled, true, '选角状态未确认前开始按钮保持停用');
  assert.equal(element('#theater-cast-toggle').disabled, true, '选角状态未确认前开关保持停用');

  // 随后开关状态明确读取失败；/stories 已确认当前角色路径，恢复操作时必须补处理此前被拦下的回执。
  await resolveRequest(await waitFor(/\/cast\/state$/), 500, { ok: false, reason: 'numeric_cast_state_unavailable' });
  await settle();
  assert.equal(element('#theater-cast-error').hidden, false, '选角状态读取失败仍应显示错误');
  assert.equal(element('#theater-start-btn').disabled, false, '当前角色路径恢复后开始按钮应恢复可用');
  assert.equal(element('#theater-modal').hidden, false, '明确失败并恢复当前角色路径后应补弹归档询问');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/,
    '恢复后应询问是否写入此前被拦下的待处理回执');
  assert.equal(requests.some(request => /\/session\/archive$/.test(request.url)), false,
    '弹窗确认前不得直接发送归档请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_cast_state_failure_restores_pending_archive_prompt():
    _run_node(_OPTIONS_HARNESS + _CAST_STATE_FAILURE_RESTORES_PENDING_ARCHIVE_PROMPT_SCENARIO)


_CAST_STATE_RETRY_FAILURE_RESTORES_PENDING_ARCHIVE_PROMPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
  // 首次开关读取明确失败，随后玩家点击重试；重试在途时列表、回执与档案先返回。
  await resolveRequest(await waitFor(/\/cast\/state$/), 500, { ok: false, reason: 'numeric_cast_state_unavailable' });
  const retry = element('#theater-cast-retry-btn');
  assert.equal(retry.hidden, false, '选角状态读取失败后应显示重试入口');
  retry.listeners.click.call(retry);
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 1, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 1 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 1,
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  assert.equal(element('#theater-modal').hidden, true, '开关重试在途时不得弹出归档询问');
  assert.equal(element('#theater-start-btn').disabled, true, '开关重试在途时开始按钮保持停用');

  // 重试再次明确失败，当前角色路径恢复后也必须补处理被拦下的回执。
  await resolveRequest(await waitFor(/\/cast\/state$/), 500, { ok: false, reason: 'numeric_cast_state_unavailable' });
  await settle();
  assert.equal(element('#theater-start-btn').disabled, false, '重试仍失败后当前角色路径应恢复可用');
  assert.equal(element('#theater-modal').hidden, false, '重试仍明确失败后应补弹待处理归档询问');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/,
    '重试恢复后应询问是否写入此前被拦下的待处理回执');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_cast_state_retry_failure_restores_pending_archive_prompt():
    _run_node(_OPTIONS_HARNESS + _CAST_STATE_RETRY_FAILURE_RESTORES_PENDING_ARCHIVE_PROMPT_SCENARIO)


_CAST_STATE_NON_EXPLICIT_FAILURE_STAYS_LOCKED_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  // 首次读取遇到网络断开；服务端仍可能保留着可读的选角配置，不能启用当前角色兜底。
  const firstState = await waitFor(/\/cast\/state$/);
  firstState.resolve(Promise.reject(new Error('network down')));
  await settle();
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', ended_reason: 'user_exit', revision: 2 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  const retry = element('#theater-cast-retry-btn');
  assert.equal(element('#theater-cast-error').hidden, false, '网络失败仍应显示读取错误');
  assert.equal(retry.hidden, false, '网络失败应保留重试入口');
  assert.equal(element('#theater-start-btn').disabled, true, '网络失败时不得按当前角色开演');
  assert.equal(element('#theater-forget-memory-btn').disabled, true, '网络失败时不得按当前角色遗忘记忆');
  assert.equal(element('#theater-cast-toggle').disabled, true, '网络失败时选角控件保持停用');
  assert.equal(element('#theater-cast-select').disabled, true, '网络失败时选角下拉保持停用');

  async function retryStillLocked(status, data, message) {
    retry.listeners.click.call(retry);
    await resolveRequest(await waitFor(/\/cast\/state$/), status, data);
    await settle();
    assert.equal(element('#theater-start-btn').disabled, true, message + '时不得按当前角色开演');
    assert.equal(element('#theater-forget-memory-btn').disabled, true, message + '时不得按当前角色遗忘记忆');
    assert.equal(element('#theater-cast-toggle').disabled, true, message + '时选角控件保持停用');
    assert.equal(element('#theater-cast-select').disabled, true, message + '时选角下拉保持停用');
    assert.equal(retry.hidden, false, message + '后仍应保留重试入口');
  }
  // 200 的失败体、503 的同类错误码和 200 的无效响应都不是服务端明确报告的配置不可读。
  await retryStillLocked(200, { ok: false, reason: 'numeric_cast_state_unavailable' }, '非 500 响应');
  await retryStillLocked(503, { ok: false, reason: 'numeric_cast_state_unavailable' }, '503 响应');
  await retryStillLocked(200, { ok: true }, '无效响应');

  // 只有 500 numeric_cast_state_unavailable 才允许恢复当前角色操作。
  retry.listeners.click.call(retry);
  await resolveRequest(await waitFor(/\/cast\/state$/), 500, { ok: false, reason: 'numeric_cast_state_unavailable' });
  await settle();
  assert.equal(element('#theater-start-btn').disabled, false, '明确配置不可读后当前角色开演应恢复可用');
  assert.equal(element('#theater-forget-memory-btn').disabled, false, '明确配置不可读后当前角色遗忘入口应恢复可用');
  assert.equal(element('#theater-cast-toggle').disabled, true, '明确配置不可读仍不得启用选角开关');
  assert.equal(element('#theater-cast-select').disabled, true, '明确配置不可读仍不得启用选角下拉');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_cast_state_non_explicit_failure_stays_locked():
    _run_node(_OPTIONS_HARNESS + _CAST_STATE_NON_EXPLICIT_FAILURE_STAYS_LOCKED_SCENARIO)


_CAST_STATE_UNREADABLE_UNCONFIRMED_CURRENT_CHARACTER_STAYS_LOCKED_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  for (let i = 0; i < 5 && !requests.some(request => /\/cast\/state$/.test(request.url)); i += 1) await tick();
  const castStateIndex = requests.findIndex(request => /\/cast\/state$/.test(request.url));
  assert.ok(castStateIndex >= 0, '应当发出请求 /cast/state');
  const [castState] = requests.splice(castStateIndex, 1);
  castState.resolve({ status: 500, ok: false, json: async () => ({ ok: false, reason: 'numeric_cast_state_unavailable' }) });
  await tick(); await tick(); await tick();
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: false, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  assert.equal(element('#theater-start-btn').disabled, true, '未确认当前角色路径时开始按钮保持停用');
  assert.equal(element('#theater-forget-memory-btn').disabled, true, '未确认当前角色路径时遗忘按钮保持停用');
  assert.equal(element('#theater-cast-toggle').disabled, true, '未确认当前角色路径时选角设置仍停用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_unreadable_cast_state_without_current_character_confirmation_stays_locked():
    _run_node(_OPTIONS_HARNESS + _CAST_STATE_UNREADABLE_UNCONFIRMED_CURRENT_CHARACTER_STAYS_LOCKED_SCENARIO)


def test_selector_waits_for_confirmed_casting_before_prompting_for_the_active_receipt():
    _run_node(_OPTIONS_HARNESS + _CAST_PENDING_RECEIPT_WAITS_FOR_BINDING_SCENARIO)


def test_selector_rereads_the_cast_options_when_the_character_switched_during_a_save():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_DURING_SAVE_SCENARIO)


def test_selector_reloads_stories_when_the_character_switch_invalidated_the_view_during_a_save():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_DURING_SAME_BINDING_SAVE_RECOVERS_LIST_SCENARIO)


def test_selector_keeps_the_imported_story_when_the_character_switched_during_the_import_refresh():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_DURING_IMPORT_KEEPS_IMPORTED_STORY_SCENARIO)


def test_selector_reloads_stories_when_the_save_response_arrives_before_the_switch_read():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_DURING_SAVE_POST_FIRST_RECOVERS_LIST_SCENARIO)


def test_selector_confirms_binding_before_reloading_stories_after_character_switch():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_CONFIRMS_BINDING_BEFORE_RELOADING_STORIES_SCENARIO)


def test_selector_stale_binding_read_does_not_reload_new_character_view():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_STALE_BINDING_READ_DOES_NOT_RELOAD_NEW_VIEW_SCENARIO)


def test_selector_recovers_the_invalidated_view_when_a_cast_retry_lands_before_the_switch_read():
    _run_node(_OPTIONS_HARNESS + _CAST_RETRY_AFTER_SWITCH_RECOVERS_THE_INVALIDATED_VIEW_SCENARIO)


def test_selector_keeps_the_cast_controls_locked_while_a_session_runs():
    _run_node(_OPTIONS_HARNESS + _CAST_ACTIVE_SCENARIO)


def test_selector_unlocks_the_cast_controls_after_the_end_receipt_is_handled():
    _run_node(_OPTIONS_HARNESS + _CAST_PENDING_RECEIPT_SCENARIO)


def test_selector_decided_save_takes_over_an_in_flight_pin_refresh():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CAST_DECIDED_SAVE_TAKES_OVER_IN_FLIGHT_PIN_REFRESH_SCENARIO)


def test_selector_decided_save_keeps_the_save_result_when_the_list_refresh_fails():
    _run_node(_OPTIONS_HARNESS + _CAST_DECIDED_SAVE_REPORTS_SAVE_WHEN_LIST_REFRESH_FAILS_SCENARIO)


def test_selector_verifies_an_ambiguous_save_before_offering_save_or_skip():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_OUTCOME_VERIFY_SCENARIO)


def test_selector_recovers_an_interrupted_writing_archive_with_the_same_request_id():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_WRITING_RECOVERY_SCENARIO)


def test_selector_names_the_cast_character_in_the_forget_confirmation():
    _run_node(_OPTIONS_HARNESS + _CAST_FORGET_CONFIRM_SCENARIO)


def test_selector_keeps_baseline_entries_usable_when_casting_is_off_and_the_roster_fails():
    _run_node(_OFF_ROSTER_FAILURE_HARNESS + _CAST_OFF_ROSTER_FAILURE_SCENARIO)


def test_selector_keeps_baseline_entries_usable_when_the_roster_fails_while_casting_is_on():
    _run_node(_OPTIONS_HARNESS + _CAST_ROSTER_FAILURE_KEEPS_ACTIONS_SCENARIO)


def test_selector_offers_retry_when_the_post_enable_reread_fails():
    _run_node(_OPTIONS_HARNESS + _CAST_ENABLE_REREAD_FAILURE_RETRY_SCENARIO)


def test_selector_retries_the_story_list_after_a_cast_switch_failure_and_can_start():
    _run_node(_OPTIONS_HARNESS + _CAST_STORY_LIST_RETRY_SCENARIO)


def test_selector_recovers_cast_state_when_retrying_list_after_an_initial_list_failure():
    _run_node(_OPTIONS_HARNESS + _CAST_STORY_LIST_RETRY_AFTER_INITIAL_FAILURE_SCENARIO)


def test_selector_can_turn_casting_off_when_the_story_list_for_the_bound_character_fails():
    _run_node(_OPTIONS_HARNESS + _CAST_STORY_LIST_FAILURE_ALLOWS_TURNING_CAST_OFF_SCENARIO)


def test_selector_recovers_a_failed_story_list_with_one_click_when_the_roster_retry_succeeds():
    _run_node(_OPTIONS_HARNESS + _CAST_ROSTER_RETRY_RECOVERS_FAILED_STORY_LIST_SCENARIO)


def test_selector_discards_a_superseded_story_list_success_after_a_concurrent_import():
    _run_node(_OPTIONS_HARNESS + _CAST_STORY_LIST_RETRY_STALE_SUCCESS_SCENARIO)


def test_selector_discards_a_superseded_story_list_failure_after_a_concurrent_import():
    _run_node(_OPTIONS_HARNESS + _CAST_STORY_LIST_RETRY_STALE_FAILURE_SCENARIO)


def test_selector_keeps_the_manual_story_selection_made_while_a_list_retry_is_in_flight():
    _run_node(_OPTIONS_HARNESS + _CAST_STORY_LIST_RETRY_PRESERVES_MANUAL_SELECTION_SCENARIO)


def test_selector_keeps_the_manual_selection_made_while_a_roster_retry_reloads_the_list():
    _run_node(_OPTIONS_HARNESS + _CAST_ROSTER_RETRY_PRESERVES_MANUAL_SELECTION_SCENARIO)


def test_selector_does_not_lock_cast_controls_with_another_storys_pending_receipt():
    _run_node(_OPTIONS_HARNESS + _CAST_OTHER_STORY_PENDING_RECEIPT_SCENARIO)


def test_selector_automatically_rereads_the_list_for_the_confirmed_binding_after_old_failure():
    _run_node(_OPTIONS_HARNESS + _CAST_OLD_BINDING_LIST_FAILURE_RECOVERS_CONFIRMED_BINDING_SCENARIO)


def test_selector_recovers_the_list_after_a_binding_confirmed_follows_an_initial_failure():
    _run_node(_OPTIONS_HARNESS + _CAST_LIST_FAILURE_BEFORE_BINDING_CONFIRM_RECOVERS_SCENARIO)


def test_selector_locks_cast_controls_while_a_session_progress_read_is_in_flight():
    _run_node(_OPTIONS_HARNESS + _CAST_SESSION_LOADING_LOCKS_CONTROLS_SCENARIO)


def test_selector_keeps_cast_controls_locked_after_session_progress_read_failure():
    _run_node(_OPTIONS_HARNESS + _CAST_SESSION_STATUS_UNKNOWN_LOCKS_CONTROLS_SCENARIO)


def test_selector_reloads_confirmed_cast_binding_after_session_active_conflict():
    _run_node(_OPTIONS_HARNESS + _CAST_CONFLICT_RELOADS_CONFIRMED_BINDING_SCENARIO)


def test_selector_shows_cast_retry_when_conflict_binding_reload_fails():
    _run_node(_OPTIONS_HARNESS + _CAST_CONFLICT_READ_FAILURE_KEEPS_RETRY_SCENARIO)


def test_selector_clears_unknown_session_state_after_confirmed_start_and_end():
    _run_node(_OPTIONS_HARNESS + _CAST_SESSION_UNKNOWN_CLEARS_AFTER_START_AND_END_SCENARIO)


def test_selector_reloads_confirmed_binding_when_conflict_waits_while_switching_to_memory_only_story():
    _run_node(_OPTIONS_HARNESS + _CAST_CONFLICT_MEMORY_ONLY_SWITCH_STILL_RELOADS_BINDING_SCENARIO)


def test_selector_lets_an_in_flight_import_rebind_after_conflict_recovery():
    _run_node(_OPTIONS_HARNESS + _CAST_CONFLICT_IMPORT_LIST_IN_FLIGHT_REBINDS_AND_KEEPS_SELECTION_SCENARIO)


def test_selector_releases_old_session_loading_when_import_rebind_fails_after_conflict():
    _run_node(_OPTIONS_HARNESS + _CAST_CONFLICT_IMPORT_LIST_FAILURE_RELEASES_OLD_SESSION_LOADING_SCENARIO)


def test_selector_rereads_session_when_conflict_retry_confirms_same_binding():
    _run_node(_OPTIONS_HARNESS + _CAST_CONFLICT_RETRY_SAME_BINDING_REREADS_SESSION_SCENARIO)


def test_selector_defers_conflict_retry_session_reread_until_busy_delete_ends():
    _run_node(_OPTIONS_HARNESS + _CAST_CONFLICT_RETRY_BUSY_DELETE_DEFERS_SESSION_REREAD_SCENARIO)


def test_selector_old_archive_verification_does_not_clear_a_newer_unknown_lock():
    _run_node(_OPTIONS_HARNESS + _CAST_OLD_ARCHIVE_VERIFY_STALE_SELECTION_KEEPS_UNKNOWN_LOCK_SCENARIO)


def test_selector_character_switch_during_initial_save_verification_defers_list_reload():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_DURING_SAVE_REREAD_DEFERS_LIST_RELOAD_SCENARIO)


def test_selector_auto_rereads_cast_save_verification_in_new_character_epoch():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_DURING_SAVE_VERIFY_REREADS_NEW_EPOCH_SCENARIO)


def test_selector_leaves_an_in_flight_imported_list_to_rebind_instead_of_init_recovery():
    _run_node(_OPTIONS_HARNESS + _CAST_IMPORT_LIST_IN_FLIGHT_SURVIVES_INIT_BINDING_RECOVERY_SCENARIO)


def test_selector_superseded_initial_list_does_not_lock_binding_after_import():
    _run_node(_OPTIONS_HARNESS + _CAST_SUPERSEDED_INITIAL_LIST_DOES_NOT_LOCK_BINDING_AFTER_IMPORT_SCENARIO)


def test_selector_conflict_import_handoff_ends_detail_leaving():
    _run_node(_OPTIONS_HARNESS + _CAST_CONFLICT_IMPORT_HANDOFF_ENDS_DETAIL_LEAVING_SCENARIO)


def test_selector_old_archive_stale_verify_keeps_current_archive_request():
    _run_node(_OPTIONS_HARNESS + _CAST_OLD_ARCHIVE_STALE_VERIFY_KEEPS_CURRENT_ARCHIVE_REQUEST_SCENARIO)


def test_selector_offers_list_retry_after_import_failure_with_ready_binding():
    _run_node(_OPTIONS_HARNESS + _IMPORT_LIST_FAILURE_OFFERS_LIST_RETRY_WITH_READY_BINDING_SCENARIO)


def test_selector_shows_import_feedback_in_empty_library_after_list_failure():
    _run_node(_OPTIONS_HARNESS + _IMPORT_LIST_FAILURE_ON_EMPTY_LIBRARY_KEEPS_FEEDBACK_VISIBLE_SCENARIO)


def test_selector_old_archive_stale_verify_rereads_failed_current_archive_request():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_STALE_VERIFY_REREADS_FAILED_CURRENT_ARCHIVE_SCENARIO)


_OLD_ARCHIVE_STALE_VERIFY_REREADS_AFTER_INFLIGHT_SELECTION_ARCHIVE_FAILURE_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a$/);

  // 旧档核对仍在途时重选同剧本，进度确认旧会话不存在而清理旧回执；当前选剧档案请求仍在途。
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_a$/), 404, {
    ok: false, reason: 'numeric_session_not_found',
  });
  const freshArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a$/.test(request.url)), false,
    '交接给仍在途的选剧档案请求时不得抢先补读');

  // 该在途请求随后失败：旧档发布已确认，旧回执收尾必须补读一次档案列表。
  await resolveRequest(freshArchives, 503, { ok: false, reason: 'archives_unavailable' });
  const fallbackRefresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(fallbackRefresh, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 1, '在途选剧档案请求失败后应补读已发布的旧档');
  assert.equal(element('#theater-inline-feedback').hidden, true, '补读成功应清除档案列表读取错误');
  assert.equal(element('#theater-selector-status').textContent, '就绪', '补读成功应恢复就绪状态');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下/,
    '档案补读不是保存成功提示');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_old_archive_stale_verify_rereads_after_inflight_selection_archive_failure():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_STALE_VERIFY_REREADS_AFTER_INFLIGHT_SELECTION_ARCHIVE_FAILURE_SCENARIO)


_CLEARED_PUBLISH_RESPONSE_REFRESHES_ARCHIVES_AFTER_SELECTION_RESUME_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  element('#theater-modal').hidden = true;
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'user_exit', revision: 6, lifecycle_revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 6,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const publish = await waitFor(/\/session\/archive$/);
  const card = element('#theater-story-list').children[0];
  assert.equal(card.dataset.storyId, 'story_a');
  card.listeners.click();
  const reselectActive = await waitFor(/\/session\/active\?story_id=story_a$/);
  await resolveRequest(reselectActive, 200, { ok: true, session: {
    session_id: 'session_old', status: 'active', revision: 6, lifecycle_revision: 7, continuation_allowed: true,
  } });
  const selectionArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(selectionArchives, 200, { ok: true, archives: [] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 0,
    '发布前返回的选剧快照不含待发布档案');

  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const refreshed = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(refreshed, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 1,
    '发布成功后应补读并显示刚发布的档案');
  assert.equal(element('#theater-modal').hidden, true,
    '被选剧清除的旧回执不得重新弹出询问');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下/,
    '不得显示旧回执的保存成功提示');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_cleared_publish_success_refreshes_archives_after_selection_resume():
    _run_node(_OPTIONS_HARNESS + _CLEARED_PUBLISH_RESPONSE_REFRESHES_ARCHIVES_AFTER_SELECTION_RESUME_SCENARIO)


_OLD_ARCHIVE_HANDOFF_FALSE_REREADS_AFTER_NEWER_SELECTION_FAILURE_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a$/);
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_a$/), 404, {
    ok: false, reason: 'numeric_session_not_found',
  });
  const freshArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a$/.test(request.url)), false,
    '交接给仍在途的选剧档案请求时不得抢先补读');

  // 玩家再次点 A，新进度请求断线：推进世代并清空档案，但没有发出新的档案请求。
  card.listeners.click();
  const secondActive = await waitFor(/\/session\/active\?story_id=story_a$/);
  secondActive.resolve(Promise.reject(new Error('network down')));
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 0, '进度读取失败后档案列表已被清空（场景前提）');

  // 已交接的旧请求因世代推进返回 false；没有有效后继请求时必须补读已发布档案。
  await resolveRequest(freshArchives, 200, { ok: true, archives: [] });
  await settle();
  const fallbackRefresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(fallbackRefresh, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 1,
    '交接请求返回 false 且无有效后继请求时应补读已发布档案');
  assert.match(element('#theater-inline-feedback').textContent, /演绎进度读取失败/,
    '补读不得覆盖较新的进度读取错误');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_old_archive_handoff_false_rereads_after_newer_selection_failure():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_HANDOFF_FALSE_REREADS_AFTER_NEWER_SELECTION_FAILURE_SCENARIO)


_OLD_ARCHIVE_RECOVERY_DOES_NOT_BLOCK_NEW_STORY_PROMPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  element('#theater-modal').hidden = true;
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const api = window.__theaterInternals;
  assert.ok(api, '场景前提：测试应暴露选剧内部状态');
  assert.equal(api.state.storyId, 'story_a', '首轮应选中 story_a');
  const publish = await waitFor(/\/session\/archive$/);
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a$/);
  const cardA = element('#theater-story-list').children.find(card => card.dataset.storyId === 'story_a');
  cardA.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_a$/), 404, {
    ok: false, reason: 'numeric_session_not_found',
  });
  const freshArchivesA = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  assert.equal(api.state.memoryPromptActive, false,
    '旧档恢复等待期间应释放旧询问所有权，让新剧本可以立即发起询问');

  const cardB = element('#theater-story-list').children.find(card => card.dataset.storyId === 'story_b');
  cardB.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_b$/), 200, {
    ok: true,
    session: { session_id: 'session_b', status: 'ended', ended_reason: 'completed', revision: 2 },
    end_receipt_id: 'receipt_b',
    end_receipt_revision: 2,
    archive_status: 'pending',
    archive_request_id: 'archive_b',
  });
  await resolveRequest(await waitFor(/\/memory\/archives\?story_id=story_b$/), 200, {
    ok: true,
    archives: [],
  });
  await settle();
  assert.equal(api.state.storyId, 'story_b');
  assert.equal(element('#theater-modal').hidden, false,
    '新剧本 B 的归档询问不应等待旧剧本 A 的在途档案恢复');
  assert.match(element('#theater-modal-title').textContent, /是否让 N.E.K.O 记下本次演绎内容/);
  assert.equal(api.state.memoryPromptActive, true, 'B 取得询问所有权');

  freshArchivesA.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [] }) });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, 'A 的收尾不得关闭 B 的归档询问');
  assert.equal(api.state.memoryPromptActive, true, 'A 的 finally 不得清除 B 已取得的询问所有权');
  assert.equal(api.state.pendingEnd.story_id, 'story_b');

  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  const skip = await waitFor(/\/session\/archive\/skip$/);
  assert.equal(JSON.parse(skip.options.body).story_id, 'story_b');
  skip.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  assert.equal(element('#theater-modal').hidden, true);
  assert.equal(api.state.memoryPromptActive, false);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_old_archive_recovery_does_not_block_new_story_prompt():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _OLD_ARCHIVE_RECOVERY_DOES_NOT_BLOCK_NEW_STORY_PROMPT_SCENARIO)


_VIEW_ARCHIVE_REQUIRES_CONFIRMED_BINDING_SCENARIO = r"""async function run() {
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  // 选角开关读取仍在途时，当前角色列表和档案可以先返回并渲染。
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [
    { session_id: 'old_session', revision: 3, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  const archiveNodes = [];
  (function walk(node) {
    for (const child of node.children || []) {
      archiveNodes.push(child);
      walk(child);
    }
  })(element('#theater-memory-list'));
  const view = archiveNodes.find(child => child.dataset && child.dataset.theaterViewSession === 'old_session');
  const pin = archiveNodes.find(child => child.dataset && child.dataset.theaterPinSession === 'old_session');
  assert.ok(view, '场景前提：档案行应带查看按钮');
  assert.ok(pin, '场景前提：档案行应带收藏按钮');
  assert.equal(view.disabled, true, '选角绑定未确认时查看按钮必须停用');
  assert.equal(pin.disabled, true, '选角绑定未确认时收藏按钮必须停用');
  view.listeners.click.call(view);
  pin.listeners.click.call(pin);
  for (let i = 0; i < 6; i += 1) await tick();
  assert.equal(requests.some(request => /\/memory\/archive\?/.test(request.url)), false,
    '绑定未确认时点击查看不得发出档案详情请求');
  assert.equal(requests.some(request => /\/memory\/archive\/pin$/.test(request.url)), false,
    '绑定未确认时点击收藏不得发出收藏请求');
  // 服务端确认关闭选角后绑定就绪，查看入口恢复可用（夹具的 querySelectorAll 为空，直接验证入口守卫）。
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  assert.equal(window.__theaterInternals.bindingReady(), true, '服务端确认绑定后入口应就绪');
  view.listeners.click.call(view);
  for (let i = 0; i < 6; i += 1) await tick();
  assert.ok(requests.some(request => /\/memory\/archive\?story_id=story_a&session_id=old_session/.test(request.url)),
    '绑定确认后查看操作应可发起详情请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_view_archive_requires_confirmed_binding():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _VIEW_ARCHIVE_REQUIRES_CONFIRMED_BINDING_SCENARIO)


_CLEARED_OLD_RECEIPT_REFRESHES_A_WHILE_B_RECEIPT_REMAINS_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  element('#theater-modal').hidden = true;
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'user_exit', revision: 6, lifecycle_revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 6,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  const api = window.__theaterInternals;
  const publish = await waitFor(/\/session\/archive$/);
  const cardA = element('#theater-story-list').children.find(card => card.dataset.storyId === 'story_a');
  // 玩家重选 A：另一窗口已续演，选剧清除 A 的旧回执，但旧补发仍在途。
  cardA.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_a$/), 200, { ok: true, session: {
    session_id: 'session_old', status: 'active', revision: 6, lifecycle_revision: 7, continuation_allowed: true,
  } });
  await resolveRequest(await waitFor(/\/memory\/archives\?story_id=story_a$/), 200, { ok: true, archives: [] });
  await settle();
  // 打开有正式待处理回执的 B（跨窗口通知经 /active 确认成正式回执）。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: {
    schema: 'neko.theater.interpage.v1',
    action: 'theater:post-end',
    story_id: 'story_b',
    session_id: 'session_b',
    end_receipt_id: 'receipt_b',
  } });
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_b$/), 200, {
    ok: true,
    session: { session_id: 'session_b', status: 'ended', ended_reason: 'user_exit', revision: 2 },
    end_receipt_id: 'receipt_b',
    end_receipt_revision: 2,
    archive_status: 'pending',
    archive_request_id: 'archive_b',
  });
  await resolveRequest(await waitFor(/\/memory\/archives\?story_id=story_b$/), 200, { ok: true, archives: [] });
  await settle();
  assert.equal(api.state.pendingEnd.story_id, 'story_b', '场景前提：B 的正式待处理回执已载入');
  // 再回到 A：A 的进度读取保留属于 B 的回执。
  cardA.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_a$/), 200, { ok: true, session: {
    session_id: 'session_old', status: 'active', revision: 6, lifecycle_revision: 7, continuation_allowed: true,
  } });
  await resolveRequest(await waitFor(/\/memory\/archives\?story_id=story_a$/), 200, { ok: true, archives: [] });
  await settle();
  assert.equal(api.state.storyId, 'story_a');
  assert.equal(api.state.pendingEnd.story_id, 'story_b', '回到 A 时保留 B 的正式回执（场景前提）');

  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const refreshed = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(refreshed, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 1,
    'B 的回执不得阻止 A 在发布成功后刷新并显示新档案');
  assert.equal(api.state.pendingEnd.story_id, 'story_b', 'A 的迟到发布结果不得清掉 B 的回执');
  assert.equal(element('#theater-modal').hidden, true, '不得重新显示 A 的旧回执询问');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下/,
    '不得显示 A 的旧回执保存成功提示');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_cleared_old_receipt_refreshes_a_while_b_receipt_remains():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CLEARED_OLD_RECEIPT_REFRESHES_A_WHILE_B_RECEIPT_REMAINS_SCENARIO)


_CLEARED_RECEIPT_LATE_PUBLISH_FAILURE_KEEPS_CURRENT_FEEDBACK_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  element('#theater-modal').hidden = true;
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'user_exit', revision: 6, lifecycle_revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  const publish = await waitFor(/\/session\/archive$/);
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_a$/), 200, { ok: true, session: {
    session_id: 'session_old', status: 'active', revision: 6, lifecycle_revision: 7, continuation_allowed: true,
  } });
  await resolveRequest(await waitFor(/\/memory\/archives\?story_id=story_a$/), 200, { ok: true, archives: [
    { session_id: 'old_session', revision: 3, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  // 选剧清除旧回执后，玩家操作产生了一条较新的失败反馈。
  const archiveNodes = [];
  (function walk(node) {
    for (const child of node.children || []) {
      archiveNodes.push(child);
      walk(child);
    }
  })(element('#theater-memory-list'));
  const pin = archiveNodes.find(child => child.dataset && child.dataset.theaterPinSession === 'old_session');
  assert.ok(pin, '场景前提：档案行应带收藏按钮');
  pin.listeners.click.call(pin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  await resolveRequest(pinRequest, 500, { ok: false, reason: 'pin_failed' });
  await settle();
  const feedbackBefore = element('#theater-inline-feedback').textContent;
  assert.match(feedbackBefore, /收藏状态更新失败/);
  // 被选剧清除的旧回执此时才返回失败：不得用其未发布提示覆盖当前反馈。
  await resolveRequest(publish, 500, { ok: false, reason: 'archive_unavailable' });
  await settle();
  assert.equal(element('#theater-inline-feedback').textContent, feedbackBefore,
    '被选剧清除的旧回执迟到的失败结果不得改写当前反馈');
  assert.equal(element('#theater-modal').hidden, true);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_cleared_receipt_late_publish_failure_keeps_current_feedback():
    _run_node(_OPTIONS_HARNESS + _CLEARED_RECEIPT_LATE_PUBLISH_FAILURE_KEEPS_CURRENT_FEEDBACK_SCENARIO)


_CLEARED_PUBLISH_SUCCESS_WAITS_FOR_PREPUBLISH_PIN_REFRESH_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  function findPin(sessionId) {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset
      && child.dataset.theaterPinSession === sessionId);
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  element('#theater-modal').hidden = true;
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'user_exit', revision: 6, lifecycle_revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 6,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [
    { session_id: 'old_session', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  const publish = await waitFor(/\/session\/archive$/);
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_a$/), 200, { ok: true, session: {
    session_id: 'session_old', status: 'active', revision: 6, lifecycle_revision: 7, continuation_allowed: true,
  } });
  await resolveRequest(await waitFor(/\/memory\/archives\?story_id=story_a$/), 200, { ok: true, archives: [
    { session_id: 'old_session', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  const pin = findPin('old_session');
  assert.equal(pin.textContent, '收藏', '场景前提：档案初始未收藏');
  pin.listeners.click.call(pin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  assert.equal(JSON.parse(pinRequest.options.body).pinned, true);
  await resolveRequest(pinRequest, 200, { ok: true });
  // 收藏刷新已发出但尚未返回，此时旧回执的发布成功响应到达。
  const pinRefresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(publish, 200, { ok: true });
  await settle();
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a$/.test(request.url)), false,
    '补读前必须先等待仍在途的收藏刷新，不能抢先补读把它作废');
  await resolveRequest(pinRefresh, 200, { ok: true, archives: [
    { session_id: 'old_session', revision: 6, episode_status: 'completed', pinned: true },
  ] });
  await settle();
  const fallbackRefresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(fallbackRefresh, 503, { ok: false, reason: 'memory_archives_unavailable' });
  await settle();
  assert.equal(findPin('old_session').textContent, '取消收藏',
    '发布前收藏刷新成功的结果应被采用，后续补读失败也不得丢掉收藏状态');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_cleared_publish_success_waits_for_prepublish_pin_refresh():
    _run_node(_OPTIONS_HARNESS + _CLEARED_PUBLISH_SUCCESS_WAITS_FOR_PREPUBLISH_PIN_REFRESH_SCENARIO)


_OLD_ARCHIVE_HANDOFF_FALSE_TRACKS_SUCCESSOR_FAILURE_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  element('#theater-modal').hidden = true;
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  const api = window.__theaterInternals;
  const publish = await waitFor(/\/session\/archive$/);
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  // 发布成功后核对较新演绎；玩家重选同一剧本，第一次选剧的档案请求 A 在途并被交给恢复流程。
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a$/);
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_a$/), 404, {
    ok: false, reason: 'numeric_session_not_found',
  });
  const requestA = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  assert.equal(api.state.memoryPromptActive, false, '旧询问所有权应先释放，不因等待选剧结算阻塞新询问');
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a$/.test(request.url)), false,
    '交接给请求 A 时不得抢先补读');
  // 玩家再次选择同一剧本：请求 B 取代 A。
  card.listeners.click();
  await resolveRequest(await waitFor(/\/session\/active\?story_id=story_a$/), 200, { ok: true, session: null });
  const requestB = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  // A 已过期返回 false；此时 B 仍在途，不得抢先补读。
  await resolveRequest(requestA, 200, { ok: true, archives: [] });
  await settle();
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a$/.test(request.url)), false,
    '有效后继请求 B 仍在途时不得抢先补读');
  // B 随后失败：没有更新的有效请求时必须补读刚发布的档案。
  await resolveRequest(requestB, 503, { ok: false, reason: 'memory_archives_unavailable' });
  await settle();
  const fallback = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(fallback, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 1,
    '后继请求 B 失败后应补读并显示刚发布的档案');
  assert.equal(api.state.memoryPromptActive, false, '跟踪后继请求不得占用归档询问所有权');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_old_archive_handoff_tracks_successor_failure_without_prompt_ownership():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _OLD_ARCHIVE_HANDOFF_FALSE_TRACKS_SUCCESSOR_FAILURE_SCENARIO)


def test_selector_old_archive_stale_verify_both_failures_keep_progress_error_and_unknown_lock():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_STALE_VERIFY_BOTH_FAILURES_KEEP_PROGRESS_ERROR_SCENARIO)


def test_selector_old_archive_stale_verify_keeps_current_archive_request_after_start():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_STALE_VERIFY_KEEPS_ARCHIVE_REQUEST_AFTER_START_SCENARIO)

_LIST_RETRY_FAILURE_WITH_READY_BINDING_KEEPS_CONFIRMED_SESSION_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  window.opener = { closed: false, posted: [], postMessage(payload) { this.posted.push(payload); } };
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_active', status: 'active', revision: 3, continuation_allowed: true },
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();

  const continueButton = element('#theater-continue-btn');
  const endButton = element('#theater-end-btn');
  const retry = element('#theater-cast-retry-btn');
  assert.equal(continueButton.disabled, false, '活动会话应可继续（场景前提）');
  assert.equal(endButton.hidden, false, '活动会话应显示结束按钮（场景前提）');
  assert.equal(endButton.disabled, false, '活动会话应可结束（场景前提）');

  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const importList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(importList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  assert.equal(retry.hidden, false, '导入后列表刷新失败应显示重试入口（场景前提）');
  assert.equal(endButton.hidden, false, '导入后列表失败不应清掉已确认的活动会话（场景前提）');

  retry.listeners.click.call(retry);
  const retriedList = await waitFor(/\/stories\?character_id=cast_b$/);
  assert.equal(continueButton.disabled, true, '列表重试在途时应暂时禁用继续，避免刷新作废在途续演');
  assert.equal(endButton.disabled, true, '列表重试在途时应暂时禁用结束，避免详情重读丢掉结束响应');
  element('#theater-modal').hidden = true;
  continueButton.listeners.click.call(continueButton);
  endButton.listeners.click.call(endButton);
  await settle();
  assert.equal(requests.some(request => /\/session\/session_active/.test(request.url)), false,
    '列表重试在途时点击继续不得发出续演请求');
  assert.equal(requests.some(request => new URL(request.url, 'https://local.test').pathname === '/api/theater-numeric/session/end'), false,
    '列表重试在途时点击结束不得发出结束请求');
  assert.equal(element('#theater-modal').hidden, true, '列表重试在途时点击结束不得打开确认框');
  await resolveRequest(retriedList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  assert.equal(requests.some(request => /\/session\/active\?/.test(request.url)), false,
    '同一确认绑定下重试列表只应重读列表，不得重新作废并核对角色视图');
  assert.equal(endButton.hidden, false, '列表再次失败时仍应保留结束入口，服务端会话尚未删除');
  assert.equal(endButton.disabled, false, '列表再次失败时结束入口应恢复可用');
  assert.equal(continueButton.disabled, false, '列表再次失败时已确认会话仍应可继续');
  assert.equal(retry.hidden, false, '列表再次失败后重试入口仍应保留');

  // 确认框已打开后列表重试才开始时，确认提交点也必须被拦住，不能等详情重读清掉活动会话后才返回。
  element('#theater-modal').hidden = true;
  endButton.listeners.click.call(endButton);
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '列表重试前应可正常打开结束确认框（场景前提）');
  retry.listeners.click.call(retry);
  const guardedList = await waitFor(/\/stories\?character_id=cast_b$/);
  assert.equal(endButton.disabled, true, '列表重试在途时结束按钮应保持禁用');
  element('#theater-modal-confirm').listeners.click();
  await settle();
  assert.equal(element('#theater-modal').hidden, true, '确认后应关闭结束确认框');
  assert.equal(requests.some(request => new URL(request.url, 'https://local.test').pathname === '/api/theater-numeric/session/end'), false,
    '列表重试在途时确认结束不得发出结束请求');
  await resolveRequest(guardedList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  assert.equal(endButton.hidden, false, '列表重试失败后仍应保留结束入口');
  assert.equal(endButton.disabled, false, '列表重试失败后结束入口应恢复可用');
  assert.equal(continueButton.disabled, false, '列表重试失败后继续入口应恢复可用');

  retry.listeners.click.call(retry);
  const successfulList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(successfulList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  const active = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(active, 200, { ok: true, session: { session_id: 'session_active', status: 'active', revision: 3, continuation_allowed: true } });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();
  assert.ok(element('#theater-story-list').children.some(card => card.dataset.storyId === 'story_new'),
    '重试成功后应显示导入的新剧本');
  assert.equal(endButton.hidden, false, '重试成功后活动会话仍可结束');
  assert.equal(endButton.disabled, false, '重试成功后结束入口应恢复可用');

  // 列表重试结束后，结束入口的成功响应仍应被采用并通知本体运行时。
  element('#theater-modal').hidden = true;
  endButton.listeners.click.call(endButton);
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '结束确认框应正常弹出');
  element('#theater-modal-confirm').listeners.click();
  const ended = await waitFor(/\/session\/end$/);
  assert.equal(ended.options.method, 'POST');
  await resolveRequest(ended, 200, { ok: true, session: {
    session_id: 'session_active', status: 'ended', ended_reason: 'completed', revision: 4, lifecycle_revision: 1,
  }, end_receipt_id: 'receipt_end', archive_status: 'skipped' });
  await settle();
  assert.ok(window.opener.posted.some(message => message.action === 'theater:external-end' && message.session_id === 'session_active'),
    '结束后应发送 theater:external-end 通知本体运行时');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_OLD_ARCHIVE_STALE_VERIFY_ADOPTS_PIN_REFRESH_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  function findPin() {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset && child.dataset.theaterPinSession);
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const freshActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(freshActive, 200, { ok: true, session: null });
  const freshArchives = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(freshArchives, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  const pin = findPin();
  assert.ok(pin, '场景前提：当前详情应显示可收藏的档案行');
  pin.listeners.click.call(pin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  await resolveRequest(pinRequest, 200, { ok: true });
  const pinRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);

  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a&character_id=cast_b$/.test(request.url)), false,
    '收藏刷新仍在途时，旧回执核对返回不得另发档案补读使成功刷新过期');
  await resolveRequest(pinRefresh, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: true },
  ] });
  await settle();
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a&character_id=cast_b$/.test(request.url)), false,
    '采用在途收藏刷新结果后不应再额外补读');
  assert.equal(element('#theater-memory-list').children.length, 1, '收藏刷新结果应保留档案行');
  const refreshedPin = findPin();
  assert.ok(refreshedPin, '收藏刷新结果应显示档案行');
  assert.equal(refreshedPin.textContent, '取消收藏', '收藏刷新结果应显示收藏后的状态');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_OLD_ARCHIVE_STALE_VERIFY_FALLS_BACK_AFTER_PIN_REFRESH_FAILURE_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  function findPin() {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset && child.dataset.theaterPinSession);
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const freshActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(freshActive, 200, { ok: true, session: null });
  const freshArchives = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(freshArchives, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  const pin = findPin();
  assert.ok(pin, '场景前提：当前详情应显示可收藏的档案行');
  pin.listeners.click.call(pin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  await resolveRequest(pinRequest, 200, { ok: true });
  const pinRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);

  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a&character_id=cast_b$/.test(request.url)), false,
    '收藏刷新仍在途时，旧回执核对返回不得另发档案补读');
  await resolveRequest(pinRefresh, 503, { ok: false, reason: 'archives_unavailable' });
  const fallbackRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  assert.ok(fallbackRefresh, '收藏刷新失败后旧回执收尾应补读当前详情档案');
  await resolveRequest(fallbackRefresh, 200, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: true },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 1, '补读结果应保留档案行');
  const refreshedPin = findPin();
  assert.ok(refreshedPin, '补读结果应显示档案行');
  assert.equal(refreshedPin.textContent, '取消收藏', '补读成功应显示收藏后的状态');
  assert.equal(element('#theater-inline-feedback').hidden, true, '补读成功应清除收藏刷新失败提示');
  assert.equal(element('#theater-selector-status').textContent, '就绪', '补读成功应恢复就绪状态');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_PIN_REFRESH_FAILURE_REPORTS_ARCHIVE_LIST_ERROR_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  function findPin() {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset && child.dataset.theaterPinSession);
  }
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  const pin = findPin();
  assert.ok(pin, '场景前提：应显示可收藏的档案行');
  pin.listeners.click.call(pin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  await resolveRequest(pinRequest, 200, { ok: true });
  const pinRefresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  await resolveRequest(pinRefresh, 503, { ok: false, reason: 'archives_unavailable' });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.match(feedback.textContent, /档案列表读取失败/, '收藏后刷新档案列表失败应显示档案列表读取错误');
  assert.doesNotMatch(feedback.textContent, /收藏状态更新失败/, '收藏已成功时不能把列表刷新失败说成收藏失败');
  assert.equal(element('#theater-memory-list').children.length, 1, '刷新失败应保留已显示的档案行');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_keeps_confirmed_session_when_list_retry_fails_again_with_ready_binding():
    _run_node(_OPTIONS_HARNESS + _LIST_RETRY_FAILURE_WITH_READY_BINDING_KEEPS_CONFIRMED_SESSION_SCENARIO)


def test_selector_old_archive_stale_verify_adopts_inflight_pin_refresh():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_STALE_VERIFY_ADOPTS_PIN_REFRESH_SCENARIO)


def test_selector_old_archive_stale_verify_rereads_after_pin_refresh_failure():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_STALE_VERIFY_FALLS_BACK_AFTER_PIN_REFRESH_FAILURE_SCENARIO)


def test_selector_pin_refresh_failure_reports_archive_list_error():
    _run_node(_OPTIONS_HARNESS + _PIN_REFRESH_FAILURE_REPORTS_ARCHIVE_LIST_ERROR_SCENARIO)

_LIST_RETRY_DISABLES_LAUNCH_ENTRIES_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_paused', status: 'ended', ended_reason: 'user_exit', revision: 2, continuation_allowed: true },
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();

  const startButton = element('#theater-start-btn');
  const continueButton = element('#theater-continue-btn');
  const retry = element('#theater-cast-retry-btn');
  assert.equal(startButton.disabled, false, '暂停中的会话应可重新开始（场景前提）');
  assert.equal(continueButton.disabled, false, '暂停中的会话应可继续（场景前提）');

  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const importList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(importList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  assert.equal(startButton.disabled, false, '列表刷新失败后重新开始仍应可用');
  assert.equal(continueButton.disabled, false, '列表刷新失败后继续仍应可用');

  retry.listeners.click.call(retry);
  const retriedList = await waitFor(/\/stories\?character_id=cast_b$/);
  assert.equal(startButton.disabled, true, '列表重试在途时应暂时禁用重新开始');
  assert.equal(continueButton.disabled, true, '列表重试在途时应暂时禁用继续');
  element('#theater-modal').hidden = true;
  startButton.listeners.click.call(startButton);
  continueButton.listeners.click.call(continueButton);
  await settle();
  const retryPaths = requests.map(request => new URL(request.url, 'https://local.test').pathname);
  assert.equal(retryPaths.some(path => path === '/api/theater-numeric/session/start'
    || path === '/api/theater-numeric/session/resume'
    || path === '/api/theater-numeric/session/active'), false,
    '列表重试在途时点击开始或继续不得发出启动/续演请求或提前核对 /session/active');
  assert.equal(element('#theater-modal').hidden, true, '暂停会话重开入口在列表重试期间不得打开确认框');

  await resolveRequest(retriedList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  const active = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(active, 200, { ok: true, session: { session_id: 'session_paused', status: 'ended', ended_reason: 'user_exit', revision: 2, continuation_allowed: true } });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();
  assert.equal(startButton.disabled, false, '列表重试完成后重新开始应恢复可用');
  assert.equal(continueButton.disabled, false, '列表重试完成后继续应恢复可用');
  assert.ok(element('#theater-story-list').children.some(card => card.dataset.storyId === 'story_new'),
    '列表重试成功后应显示导入的新剧本');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_disables_launch_entries_while_list_retry_is_in_flight():
    _run_node(_OPTIONS_HARNESS + _LIST_RETRY_DISABLES_LAUNCH_ENTRIES_SCENARIO)


_LIST_RETRY_SUPERSEDED_BY_IMPORT_UNLOCKS_END_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  window.opener = { closed: false, posted: [], postMessage(payload) { this.posted.push(payload); } };
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_active', status: 'active', revision: 3, continuation_allowed: true },
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();

  const endButton = element('#theater-end-btn');
  const retry = element('#theater-cast-retry-btn');
  const input = element('#theater-import-input');
  assert.equal(endButton.hidden, false, '活动会话应显示结束入口（场景前提）');
  assert.equal(endButton.disabled, false, '活动会话应可结束（场景前提）');

  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const firstImport = await waitFor(/\/packages\/import$/);
  await resolveRequest(firstImport, 200, { ok: true, package: { story_id: 'story_new' } });
  const failedList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(failedList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  assert.equal(retry.hidden, false, '导入后列表刷新失败应显示重试入口（场景前提）');

  retry.listeners.click.call(retry);
  const oldRetryList = await waitFor(/\/stories\?character_id=cast_b$/);
  assert.equal(endButton.disabled, true, '仍可能提交详情的列表重试在途时应禁用结束');

  // 旧重试在途时再导入一个剧本：新列表完成后旧重试已无法提交当前详情。
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_newer' }) }];
  input.listeners.change.call(input);
  const secondImport = await waitFor(/\/packages\/import$/);
  await resolveRequest(secondImport, 200, { ok: true, package: { story_id: 'story_newer' } });
  const freshList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(freshList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_newer', title: 'Imported newer', revision: 1, display_intro: {} },
  ] });
  const freshActive = await waitFor(/\/session\/active\?story_id=story_newer&character_id=cast_b$/);
  await resolveRequest(freshActive, 200, { ok: true, session: {
    session_id: 'session_newer', status: 'active', revision: 5, continuation_allowed: true,
  } });
  await respond(/\/memory\/archives\?story_id=story_newer&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();
  assert.equal(endButton.hidden, false, '新列表完成后应保留活动会话的结束入口');
  assert.equal(endButton.disabled, false, '已被新列表取代的旧重试不得继续禁用结束');

  // 玩家选回原剧本并确认活动会话仍在，旧重试仍不得锁住结束。
  const storyA = element('#theater-story-list').children.find(card => card.dataset.storyId === 'story_a');
  assert.ok(storyA, '场景前提：新列表应保留原剧本卡片');
  storyA.listeners.click.call(storyA);
  const activeStoryA = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(activeStoryA, 200, { ok: true, session: {
    session_id: 'session_active', status: 'active', revision: 3, continuation_allowed: true,
  } });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await settle();
  assert.equal(endButton.disabled, false, '选回原剧本并确认活动会话后旧重试仍不得禁用结束');

  element('#theater-modal').hidden = true;
  endButton.listeners.click.call(endButton);
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '旧重试已被取代后应能打开结束确认框');
  element('#theater-modal-confirm').listeners.click();
  const ended = await waitFor(/\/session\/end$/);
  await resolveRequest(ended, 200, {
    ok: true,
    session: { session_id: 'session_active', status: 'ended', ended_reason: 'completed', revision: 4, lifecycle_revision: 1 },
    end_receipt_id: 'receipt_end',
    archive_status: 'skipped',
  });
  await settle();
  assert.ok(window.opener.posted.some(message =>
    message.action === 'theater:external-end' && message.session_id === 'session_active'
  ), '旧重试已被取代时应能正常结束并通知本体');

  await resolveRequest(oldRetryList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await settle();
  assert.equal(requests.some(request => /\/session\/active\?/.test(request.url)), false,
    '被新列表取代的旧重试返回后不得再重读详情');
  assert.ok(element('#theater-story-list').children.some(card => card.dataset.storyId === 'story_newer'),
    '被取代的旧重试结果不得覆盖当前列表');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_superseded_list_retry_does_not_lock_end():
    _run_node(_OPTIONS_HARNESS + _LIST_RETRY_SUPERSEDED_BY_IMPORT_UNLOCKS_END_SCENARIO)


_LIST_RETRY_OWNER_SURVIVES_SUPERSEDED_RETRY_FINISH_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  window.HTMLElement = FakeElement;
  window.opener = { closed: false, posted: [], postMessage(payload) { this.posted.push(payload); } };
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_active', status: 'active', revision: 3, continuation_allowed: true },
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();

  const endButton = element('#theater-end-btn');
  const retry = element('#theater-cast-retry-btn');
  const input = element('#theater-import-input');
  assert.equal(endButton.disabled, false, '活动会话应可结束（场景前提）');

  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const firstImport = await waitFor(/\/packages\/import$/);
  await resolveRequest(firstImport, 200, { ok: true, package: { story_id: 'story_new' } });
  const firstFailedList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(firstFailedList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  assert.equal(retry.hidden, false, '导入后列表刷新失败应显示重试入口（场景前提）');

  retry.listeners.click.call(retry);
  const oldRetryList = await waitFor(/\/stories\?character_id=cast_b$/);
  assert.equal(retry.disabled, true, '当前列表世代的列表重试在途时按钮应停用');

  // 旧重试仍在途时导入新剧本；新列表刷新失败，当前列表世代已经推进。
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_newer' }) }];
  input.listeners.change.call(input);
  const secondImport = await waitFor(/\/packages\/import$/);
  await resolveRequest(secondImport, 200, { ok: true, package: { story_id: 'story_newer' } });
  const failedNewestList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(failedNewestList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  assert.equal(retry.hidden, false, '新列表刷新失败后仍应显示列表重试入口');
  assert.equal(retry.disabled, false, '旧重试已被新列表取代时列表重试按钮应恢复可点击');

  retry.listeners.click.call(retry);
  const newestRetryList = await waitFor(/\/stories\?character_id=cast_b$/);
  assert.equal(retry.disabled, true, '新的当前世代列表重试在途时按钮应停用');
  assert.equal(endButton.disabled, true, '新的当前世代列表重试在途时应禁用结束入口');

  // 旧重试晚到并收尾：不得清掉新重试的所有权与在途标记。
  await resolveRequest(oldRetryList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  await settle();
  assert.equal(retry.disabled, true, '旧重试收尾不得清掉仍在途的新重试标记');
  assert.equal(endButton.disabled, true, '旧重试收尾不得解除新重试对结束入口的禁用');

  await resolveRequest(newestRetryList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
    { story_id: 'story_newer', title: 'Imported newer', revision: 1, display_intro: {} },
  ] });
  const active = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(active, 200, { ok: true, session: { session_id: 'session_active', status: 'active', revision: 3, continuation_allowed: true } });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await settle();
  assert.equal(retry.hidden, true, '新重试成功后应隐藏列表重试入口');
  assert.equal(endButton.disabled, false, '新重试完成后结束入口应恢复可用');
  assert.ok(element('#theater-story-list').children.some(card => card.dataset.storyId === 'story_newer'),
    '新重试成功后应显示最新导入的剧本');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_retry_owner_survives_superseded_retry_finish():
    _run_node(_OPTIONS_HARNESS + _LIST_RETRY_OWNER_SURVIVES_SUPERSEDED_RETRY_FINISH_SCENARIO)


_OLD_ARCHIVE_STALE_VERIFY_REREADS_AFTER_PREPUBLISH_PIN_REFRESH_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  function findPin(sessionId) {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset
      && child.dataset.theaterPinSession
      && (sessionId === undefined || child.dataset.theaterPinSession === sessionId));
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  const pin = findPin('session_x');
  assert.ok(pin, '场景前提：旧档发布前应显示已有档案 X');
  pin.listeners.click.call(pin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  await resolveRequest(pinRequest, 200, { ok: true });
  const pinRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(pinRefresh, 200, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: true },
  ] });
  await settle();

  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  // 发布确认后开始核对较新回执时，玩家确认重新开始，但开演预检 503 只推进了选剧世代。
  const startButton = element('#theater-start-btn');
  assert.equal(startButton.disabled, false, '场景前提：应能重新开始已结束的演绎');
  element('#theater-modal').hidden = true;
  startButton.listeners.click.call(startButton);
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '重新开始应弹出替换确认框');
  element('#theater-modal-confirm').listeners.click();
  const startPrecheck = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(startPrecheck, 503, { ok: false, reason: 'service_unavailable' });
  await settle();

  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();
  const fallbackRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  assert.ok(fallbackRefresh, '发布前发出的收藏刷新不得代替发布后的档案补读');
  await resolveRequest(fallbackRefresh, 200, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: true },
    { session_id: 'session_y', revision: 6, ending_title: '刚发布的档案 Y', episode_status: 'completed', pinned: false },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 2, '发布后补读应显示刚发布的档案 Y 并保留收藏结果');
  assert.ok(findPin('session_y'), '档案列表必须包含刚发布的档案 Y');
  assert.equal(findPin('session_x').textContent, '取消收藏', '补读结果应保留收藏后的状态');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_old_archive_stale_verify_rereads_after_prepublish_pin_refresh():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_STALE_VERIFY_REREADS_AFTER_PREPUBLISH_PIN_REFRESH_SCENARIO)


_OLD_ARCHIVE_STALE_VERIFY_REREADS_AFTER_FAILED_SUCCESSOR_ARCHIVE_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  function findPin(sessionId) {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset
      && child.dataset.theaterPinSession
      && (sessionId === undefined || child.dataset.theaterPinSession === sessionId));
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);

  // 发布确认后开始核对较新回执时，玩家确认重新开始，但开演预检 503 只推进了选剧世代。
  const startButton = element('#theater-start-btn');
  assert.equal(startButton.disabled, false, '场景前提：应能重新开始已结束的演绎');
  element('#theater-modal').hidden = true;
  startButton.listeners.click.call(startButton);
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '重新开始应弹出替换确认框');
  element('#theater-modal-confirm').listeners.click();
  const startPrecheck = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(startPrecheck, 503, { ok: false, reason: 'service_unavailable' });
  await settle();

  // 导入剧本使列表刷新失败，留下可点击的列表重试入口。
  const input = element('#theater-import-input');
  input.files = [{ text: async () => JSON.stringify({ story_id: 'story_new' }) }];
  input.listeners.change.call(input);
  const importRequest = await waitFor(/\/packages\/import$/);
  await resolveRequest(importRequest, 200, { ok: true, package: { story_id: 'story_new' } });
  const failedImportList = await waitFor(/\/stories\?character_id=cast_b$/);
  await resolveRequest(failedImportList, 503, { ok: false, reason: 'stories_unavailable' });
  await settle();
  const retry = element('#theater-cast-retry-btn');
  assert.equal(retry.hidden, false, '导入后列表刷新失败应显示重试入口（场景前提）');

  // 列表重试 A 在途时收藏旧档案：产生在途的收藏刷新并保持 busy。
  retry.listeners.click.call(retry);
  const pendingRetryList = await waitFor(/\/stories\?character_id=cast_b$/);
  const pin = findPin('session_x');
  assert.ok(pin, '场景前提：旧档发布后应显示已有档案 X');
  pin.listeners.click.call(pin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  await resolveRequest(pinRequest, 200, { ok: true });
  const pinRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);

  // 旧回执核对返回后进入静默收尾，此时正在等待发布前发出的收藏刷新。
  await resolveRequest(staleVerify, 200, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await settle();

  // 列表重试成功强制重选当前剧本：进度接口 404，后继档案列表请求失败。
  await resolveRequest(pendingRetryList, 200, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_new', title: 'Imported', revision: 1, display_intro: {} },
  ] });
  const reselectActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(reselectActive, 404, { ok: false, reason: 'numeric_session_not_found' });
  const failedSuccessorArchive = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  await resolveRequest(failedSuccessorArchive, 503, { ok: false, reason: 'archives_unavailable' });
  await settle();
  assert.match(element('#theater-inline-feedback').textContent, /档案列表读取失败/,
    '场景前提：后继档案列表请求应失败并显示错误');

  // 旧收藏刷新此时才返回；最新记录是失败的后继请求，旧回执收尾必须再补读一次。
  await resolveRequest(pinRefresh, 200, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: true },
  ] });
  await settle();
  const fallbackRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  assert.ok(fallbackRefresh, '后继档案请求失败时旧回执收尾必须补读档案列表');
  await resolveRequest(fallbackRefresh, 200, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: true },
    { session_id: 'session_y', revision: 6, ending_title: '刚发布的档案 Y', episode_status: 'completed', pinned: false },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 2, '补读应恢复发布后的档案列表与收藏状态');
  assert.equal(findPin('session_x').textContent, '取消收藏', '补读结果应保留收藏后的状态');
  assert.ok(findPin('session_y'), '补读后应显示刚发布的档案 Y');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_old_archive_stale_verify_rereads_after_failed_successor_archive_request():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_STALE_VERIFY_REREADS_AFTER_FAILED_SUCCESSOR_ARCHIVE_SCENARIO)


_OLD_ARCHIVE_STALE_VERIFY_REREADS_AFTER_EPOCH_ADVANCE_WITHOUT_ARCHIVE_REQUEST_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  function findPin(sessionId) {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset
      && child.dataset.theaterPinSession
      && (sessionId === undefined || child.dataset.theaterPinSession === sessionId));
  }
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  docListeners.DOMContentLoaded();
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  const staleVerify = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  const oldPin = findPin('session_x');
  assert.ok(oldPin, '场景前提：旧详情应显示可收藏的档案行');

  // 玩家重选当前剧本，并在这条新选择读取进度期间触发收藏刷新。
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const freshActive = await waitFor(/\/session\/active\?story_id=story_a&character_id=cast_b$/);
  oldPin.listeners.click.call(oldPin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  await resolveRequest(pinRequest, 200, { ok: true });
  const pinRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);

  staleVerify.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  }) });
  await settle();

  // 选剧进度读取失败：只推进世代并清空档案，没有发出新的档案请求。
  freshActive.resolve(Promise.reject(new Error('network down')));
  await settle();
  await resolveRequest(pinRefresh, 200, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: true },
  ] });
  await settle();
  const fallbackRefresh = await waitFor(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/);
  assert.ok(fallbackRefresh, '世代推进但没有新档案请求时，旧回执收尾必须补读档案列表');
  await resolveRequest(fallbackRefresh, 200, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: true },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 1, '补读应恢复当前详情的档案列表');
  assert.equal(findPin('session_x').textContent, '取消收藏', '补读应保留收藏刷新后的状态');
  assert.equal(element('#theater-cast-toggle').disabled, true, '补读不得解除较新的会话未知锁');
  assert.match(element('#theater-inline-feedback').textContent, /演绎进度读取失败/,
    '补读不得覆盖较新的进度读取错误');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_old_archive_stale_verify_rereads_after_epoch_advance_without_archive_request():
    _run_node(_OPTIONS_HARNESS + _OLD_ARCHIVE_STALE_VERIFY_REREADS_AFTER_EPOCH_ADVANCE_WITHOUT_ARCHIVE_REQUEST_SCENARIO)


_CAST_ARCHIVE_STALE_VERIFY_HANDS_OFF_TO_PENDING_SUCCESSOR_AFTER_CAP_SCENARIO = r"""async function run() {
  async function takeRequest(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const request = requests.find(item => !item.taken && pattern.test(item.url));
      if (request) { request.taken = true; return request; }
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  function resolveRequest(request, data) {
    request.settled = true;
    request.resolve({ status: 200, ok: true, json: async () => data });
  }
  function findPin(sessionId) {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset
      && child.dataset.theaterPinSession
      && child.dataset.theaterPinSession === sessionId);
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const api = window.__theaterInternals;
  assert.ok(api, '场景前提：测试应暴露选剧内部状态');
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 };
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;

  // 发布前已发出的收藏刷新停留在途；补发核验因同剧本重选推进世代而进入旧回执收尾。
  const pinPromise = api.loadMemoryArchives('story_a', undefined, 'pin');
  const pinRefresh = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  const promptPromise = api.maybePromptMemory();
  const publish = await takeRequest(/\/session\/archive$/);
  resolveRequest(publish, { ok: true });
  const staleVerify = await takeRequest(/\/session\/active\?story_id=story_a$/);
  api.bumpSelectionEpoch();
  resolveRequest(staleVerify, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
  });
  await settle();
  assert.equal(api.state.pendingEnd, null, '旧回执发布成功后应清理本地回执并等待档案列表');

  // 等待收藏刷新期间依次出现四个后继档案请求；前三个返回时已被更新的请求取代，第四个仍在途有效。
  const s1Promise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const s1 = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(pinRefresh, { ok: true, archives: [] });
  await settle();

  const s2Promise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const s2 = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(s1, { ok: true, archives: [] });
  await settle();

  const s3Promise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const s3 = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(s2, { ok: true, archives: [] });
  await settle();

  const s4Promise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const s4 = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(s3, { ok: true, archives: [] });
  await settle();

  const pendingArchives = requests.filter(request => /\/memory\/archives/.test(request.url) && !request.settled);
  assert.equal(pendingArchives.length, 1,
    '后继等待达到上限后不得补读并抢占仍有效的最新档案请求');
  assert.equal(pendingArchives[0], s4, '应把刷新结果交给仍在途的第四个后继请求');
  let promptSettled = false;
  promptPromise.then(() => { promptSettled = true; });
  await settle();
  assert.equal(promptSettled, false, '交接后旧回执流程应继续等待仍在途的第四个后继请求');

  resolveRequest(s4, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: true },
    { session_id: 'session_published', revision: 7, episode_status: 'completed', pinned: false },
  ] });
  await Promise.all([promptPromise, s4Promise]);
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 2, '被接手的第四个请求应正常更新档案列表');
  assert.equal(findPin('session_x')?.textContent, '取消收藏', '第四个请求的结果应正常渲染收藏状态');
  await Promise.allSettled([pinPromise, s1Promise, s2Promise, s3Promise]);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_old_archive_stale_verify_hands_off_to_pending_successor_after_cap():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CAST_ARCHIVE_STALE_VERIFY_HANDS_OFF_TO_PENDING_SUCCESSOR_AFTER_CAP_SCENARIO)


_CAST_ARCHIVE_STALE_VERIFY_HANDS_OFF_TO_PENDING_SUCCESSOR_AFTER_CAP_FAILURE_SCENARIO = r"""async function run() {
  async function takeRequest(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const request = requests.find(item => !item.taken && pattern.test(item.url));
      if (request) { request.taken = true; return request; }
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  function resolveRequest(request, data) {
    request.settled = true;
    request.resolve({ status: 200, ok: true, json: async () => data });
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 };
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;

  const pinPromise = api.loadMemoryArchives('story_a', undefined, 'pin');
  const pinRefresh = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  const promptPromise = api.maybePromptMemory();
  const publish = await takeRequest(/\/session\/archive$/);
  resolveRequest(publish, { ok: true });
  const staleVerify = await takeRequest(/\/session\/active\?story_id=story_a$/);
  api.bumpSelectionEpoch();
  resolveRequest(staleVerify, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
  });
  await settle();

  const s1Promise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const s1 = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(pinRefresh, { ok: true, archives: [] });
  await settle();
  const s2Promise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const s2 = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(s1, { ok: true, archives: [] });
  await settle();
  const s3Promise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const s3 = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(s2, { ok: true, archives: [] });
  await settle();
  const s4Promise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const s4 = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(s3, { ok: true, archives: [] });
  await settle();
  let promptSettled = false;
  promptPromise.then(() => { promptSettled = true; });
  await settle();
  assert.equal(promptSettled, false, '应继续等待接手的第四个在途请求');

  // 接手的第四个请求随后失败，旧回执收尾必须补读档案列表。
  s4.settled = true;
  s4.resolve({ status: 503, ok: false, json: async () => ({ ok: false, reason: 'archives_unavailable' }) });
  const fallbackRefresh = await takeRequest(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(fallbackRefresh, { ok: true, archives: [
    { session_id: 'session_x', revision: 6, episode_status: 'completed', pinned: true },
    { session_id: 'session_published', revision: 7, episode_status: 'completed', pinned: false },
  ] });
  await promptPromise;
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 2, '接手的第四个请求失败后补读应恢复完整档案列表');
  await Promise.allSettled([pinPromise, s1Promise, s2Promise, s3Promise, s4Promise]);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_old_archive_stale_verify_rereads_after_pending_successor_failure():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CAST_ARCHIVE_STALE_VERIFY_HANDS_OFF_TO_PENDING_SUCCESSOR_AFTER_CAP_FAILURE_SCENARIO)


_CAST_ARCHIVE_PUBLISH_PENDING_REPORTS_SAVED_PENDING_SCENARIO = r"""async function run() {
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/, '应当询问是否写入记忆');

  element('#theater-modal-confirm').listeners.click();
  await respond(/\/session\/archive$/, {
    ok: true,
    archive_status: 'written',
    archive_public_pending: true,
  });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.equal(element('#theater-modal').hidden, true, '释放待发布回执后应关闭确认框');
  assert.equal(feedback.hidden, false, '成功响应但冷档待发布时应保留状态提示');
  assert.match(feedback.textContent, /本次演绎已记下/, '热记忆已写入时提示不得说成写入失败');
  assert.match(feedback.textContent, /公开档案尚未发布/, '提示应说明公开档案待补发');
  assert.doesNotMatch(feedback.textContent, /写入失败/);
  assert.equal(toggle.disabled, false, '释放待发布回执后选角开关应恢复可用');
  assert.equal(select.disabled, false, '释放待发布回执后选角下拉应恢复可用');
  assert.equal(requests.some(request => /\/session\/archive$/.test(request.url)), false,
    '成功响应报告待发布时不得在同一流程里循环补发');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_archive_publish_pending_success_reports_saved_pending():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_PUBLISH_PENDING_REPORTS_SAVED_PENDING_SCENARIO)


_CAST_ARCHIVE_REPUBLISH_STILL_PENDING_REPORTS_SAVED_PENDING_SCENARIO = r"""async function run() {
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  await respond(/\/session\/archive$/, {
    ok: true,
    archive_status: 'written',
    archive_public_pending: true,
  });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.equal(feedback.hidden, false, '自动补发仍待发布时应保留状态提示');
  assert.match(feedback.textContent, /较早的演绎已记下/, '旧回执自动补发仍待发布时应说明较早演绎已记下');
  assert.match(feedback.textContent, /公开档案尚未发布/, '提示应说明公开档案待补发');
  assert.match(feedback.textContent, /较新的演绎尚未核对/, '旧回执提示不得让较新演绎看起来已经核对');
  assert.doesNotMatch(feedback.textContent, /本次演绎已记下/, '旧回执不能把较新演绎说成本次已记下');
  assert.doesNotMatch(feedback.textContent, /写入失败/);
  assert.equal(element('#theater-cast-toggle').disabled, false, '释放待发布回执后选角开关应恢复可用');
  assert.equal(element('#theater-cast-select').disabled, false, '释放待发布回执后选角下拉应恢复可用');
  assert.equal(requests.some(request => /\/session\/archive$/.test(request.url)), false,
    '自动补发仍待发布时应释放回执，不得继续循环补发');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_archive_republish_still_pending_reports_older_saved_pending():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_REPUBLISH_STILL_PENDING_REPORTS_SAVED_PENDING_SCENARIO)


_CAST_ARCHIVE_PUBLISH_RESPONSE_DURING_SELECTION_CLEARS_RECEIPT_WHEN_SESSION_404_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  // 同剧本重选清空 state.session 并开始读取进度；补发响应在读取期间返回。
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const active = await waitFor(/\/session\/active\?story_id=story_a$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archive_public_pending: true }) });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.doesNotMatch(feedback.textContent, /本次演绎已记下|较早的演绎已记下/,
    '进度读取期间无法确认回执版本，补发响应不得先显示已记下提示');
  assert.equal(element('#theater-cast-toggle').disabled, true, '进度读取期间选角开关保持停用');

  active.resolve({ status: 404, ok: false, json: async () => ({ ok: false, reason: 'numeric_session_not_found' }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false,
    '进度读取确认旧会话不存在后应清理旧回执并解锁选角开关');
  assert.equal(element('#theater-cast-select').disabled, false,
    '进度读取确认旧会话不存在后应解锁选角下拉');
  const selectionArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  selectionArchives.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [] }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false,
    '档案列表读取完成不得重新用旧回执锁住选角');
  assert.equal(requests.some(request => /\/session\/archive$/.test(request.url)), false,
    '清理旧回执后不得重复补发归档');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_archive_publish_response_during_selection_clears_receipt_when_session_404():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_PUBLISH_RESPONSE_DURING_SELECTION_CLEARS_RECEIPT_WHEN_SESSION_404_SCENARIO)


_CAST_ARCHIVE_PUBLISH_SUCCESS_DURING_SELECTION_CLEARS_RECEIPT_WHEN_SESSION_404_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const active = await waitFor(/\/session\/active\?story_id=story_a$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a$/.test(request.url)), false,
    '进度读取期间发布成功不得提前刷新档案列表或清回执');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下|较早的演绎已记下/,
    '进度读取期间不得显示发布已核对提示');

  active.resolve({ status: 404, ok: false, json: async () => ({ ok: false, reason: 'numeric_session_not_found' }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false,
    '进度读取确认旧会话不存在后应清理旧回执并解锁选角开关');
  assert.equal(element('#theater-cast-select').disabled, false,
    '进度读取确认旧会话不存在后应解锁选角下拉');
  const selectionArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  selectionArchives.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [] }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false,
    '档案列表读取完成不得重新用旧回执锁住选角');
  assert.equal(requests.some(request => /\/session\/archive$/.test(request.url)), false,
    '清理旧回执后不得重复补发归档');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_archive_publish_success_during_selection_clears_receipt_when_session_404():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_PUBLISH_SUCCESS_DURING_SELECTION_CLEARS_RECEIPT_WHEN_SESSION_404_SCENARIO)


_CAST_ARCHIVE_PUBLISH_RESPONSE_AFTER_SELECTION_404_CLEARS_RECEIPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const active = await waitFor(/\/session\/active\?story_id=story_a$/);
  // 选剧先确认旧会话不存在，旧补发响应随后才返回：不能把已清理的回执写回或重新锁住控件。
  active.resolve({ status: 404, ok: false, json: async () => ({ ok: false, reason: 'numeric_session_not_found' }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false, '确认旧会话不存在后应解锁选角开关');
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false, '晚到的补发成功响应不得重新锁住选角开关');
  assert.equal(element('#theater-cast-select').disabled, false, '晚到的补发成功响应不得重新锁住选角下拉');
  assert.equal(element('#theater-modal').hidden, true, '已清理的旧回执不得再弹归档询问');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下|较早的演绎已记下/,
    '晚到的旧补发响应不得覆盖当前选剧反馈');
  const selectionArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  selectionArchives.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [] }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false, '档案列表读取完成不得重新用旧回执锁住选角');
  assert.equal(requests.some(request => /\/session\/archive$/.test(request.url)), false,
    '已清理旧回执后不得重复补发归档');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_archive_publish_response_after_selection_404_clears_receipt():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_PUBLISH_RESPONSE_AFTER_SELECTION_404_CLEARS_RECEIPT_SCENARIO)


_CAST_ARCHIVE_PUBLISH_REPLACED_SESSION_CLEARS_RECEIPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const archive = await waitFor(/\/session\/archive$/);
  const card = element('#theater-story-list').children[0];
  card.listeners.click();
  const active = await waitFor(/\/session\/active\?story_id=story_a$/);
  archive.resolve({ status: 200, ok: true, json: async () => ({ ok: true }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, true, '进度读取期间旧回执仍应锁住选角');

  // 另一窗口已重新开演、结束并完成归档：服务端当前会话已替换为新的已结束会话，没有待处理回执。
  active.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_new', status: 'ended', ended_reason: 'completed', revision: 7 },
  }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false,
    '确认旧会话已被新会话替换后应清理旧回执并解锁选角开关');
  assert.equal(element('#theater-cast-select').disabled, false,
    '确认旧会话已被新会话替换后应解锁选角下拉');
  assert.equal(element('#theater-modal').hidden, true, '旧回执不得在新会话上弹出归档询问');
  assert.equal(requests.some(request => /\/session\/archive$/.test(request.url)), false,
    '旧回执不得在新会话上重复补发归档');
  const selectionArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  selectionArchives.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [] }) });
  await settle();
  assert.equal(element('#theater-cast-toggle').disabled, false,
    '档案列表读取完成不得重新用旧回执锁住选角');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_archive_publish_replaced_session_clears_receipt():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_PUBLISH_REPLACED_SESSION_CLEARS_RECEIPT_SCENARIO)


_CAST_ARCHIVE_REPUBLISH_OUTCOME_UNKNOWN_REPORTS_UNVERIFIED_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 30; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  async function settle() {
    for (let i = 0; i < 10; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_b' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6 },
    end_receipt_id: 'receipt_old',
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_old',
  });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });

  const publish = await waitFor(/\/session\/archive$/);
  // 服务端可能已经发布，只是连接在返回响应前断开：结果未知，不能断言公开档案尚未发布。
  publish.resolve(Promise.reject(new Error('network down')));
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.equal(feedback.hidden, false, '补发结果未知时应保留提示');
  assert.match(feedback.textContent, /本次演绎已记下/, '结果未知时仍可说明热记忆已记下');
  assert.match(feedback.textContent, /暂时无法确认公开档案是否已发布/, '结果未知时应提示无法确认公开档案状态');
  assert.match(feedback.textContent, /重新打开剧本核对/, '结果未知时应提示重新打开剧本核对而不是自动补发');
  assert.doesNotMatch(feedback.textContent, /公开档案尚未发布/, '结果未知不得断言公开档案尚未发布');
  assert.equal(element('#theater-cast-toggle').disabled, false, '释放结果未知回执后选角开关应恢复可用');
  assert.equal(element('#theater-cast-select').disabled, false, '释放结果未知回执后选角下拉应恢复可用');
  assert.equal(requests.some(request => /\/session\/archive$/.test(request.url)), false,
    '结果未知时应释放回执，不得在同一流程里循环补发');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_archive_republish_outcome_unknown_reports_unverified():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_REPUBLISH_OUTCOME_UNKNOWN_REPORTS_UNVERIFIED_SCENARIO)


_CHECK_LATER_RELEASES_END_BUSY_BEFORE_ARCHIVE_RECOVERY_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_active', status: 'active', revision: 3, lifecycle_revision: 1, continuation_allowed: true },
  });
  const initialArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  const endButton = element('#theater-end-btn');
  const startButton = element('#theater-start-btn');
  await settle();
  assert.equal(endButton.hidden, false, '进度已返回且档案列表仍在读取时应显示结束入口（场景前提）');
  assert.equal(endButton.disabled, false, '进度已返回且档案列表仍在读取时应可结束（场景前提）');

  endButton.listeners.click.call(endButton);
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '结束确认框应弹出（场景前提）');
  element('#theater-modal-confirm').listeners.click.call(element('#theater-modal-confirm'));
  const endRequest = await waitFor(/\/session\/end$/);
  resolveRequest(endRequest, 200, {
    ok: true,
    session: { session_id: 'session_active', status: 'ended', ended_reason: 'completed', revision: 7, lifecycle_revision: 2 },
    end_receipt_id: 'receipt_older',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_public_pending: true,
    archive_request_id: 'archive_older',
  });
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });
  const verifyNewer = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(verifyNewer, 503, { ok: false, reason: 'active_unavailable' });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '较新演绎核对失败后应显示旧档核对弹窗');
  assert.match(element('#theater-modal-title').textContent, /较早的演绎已记下/);
  assert.equal(element('#theater-modal-cancel').textContent, '稍后核对');
  assert.equal(startButton.disabled, true, '结束流程仍等待档案恢复时按钮应保持忙碌（场景前提）');

  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  await settle();
  assert.equal(element('#theater-modal').hidden, true, '选择稍后核对后应关闭弹窗');
  assert.equal(startButton.disabled, false, '选择稍后核对后应立即解除结束流程忙碌状态，不得等待档案恢复');
  assert.equal(requests.some(request => /\/memory\/archives\?story_id=story_a$/.test(request.url)), false,
    '仍有效的选剧档案读取未结算前不得抢先补读');

  resolveRequest(initialArchives, 200, { ok: true, archives: [] });
  const memoryStories = await waitFor(/\/memory\/stories$/);
  resolveRequest(memoryStories, 200, { ok: true, character_id: 'cat_a', stories: [] });
  const fallback = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(fallback, 200, { ok: true, archives: [
    { session_id: 'session_active', revision: 7, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  assert.equal(element('#theater-memory-list').children.length, 1, '后台恢复完成后应显示已发布档案');
  const feedback = element('#theater-inline-feedback');
  assert.equal(feedback.hidden, false, '后台恢复完成后应显示稍后核对提示');
  assert.match(feedback.textContent, /较早的演绎已记下/, '应说明旧档已记下');
  assert.match(feedback.textContent, /暂时无法核对较新演绎/, '应保留稍后核对较新演绎提示');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_check_later_releases_end_busy_before_archive_recovery():
    _run_node(_OPTIONS_HARNESS + _CHECK_LATER_RELEASES_END_BUSY_BEFORE_ARCHIVE_RECOVERY_SCENARIO)


_CHECK_LATER_PRESERVES_ARCHIVE_LOAD_ERROR_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  let promptSettled = false;
  const promptPromise = api.maybePromptMemory();
  promptPromise.then(() => { promptSettled = true; });
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });
  const verifyNewer = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(verifyNewer, 503, { ok: false, reason: 'active_unavailable' });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '较新演绎核对失败后应显示旧档核对弹窗');
  assert.equal(promptSettled, false, '选择稍后核对前询问流程应仍等待玩家决定（场景前提）');

  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  await settle();
  assert.equal(promptSettled, true, '选择稍后核对后询问流程应立即收尾，不等待后台档案恢复');
  const fallback = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(fallback, 503, { ok: false, reason: 'archives_unavailable' });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.equal(feedback.hidden, false, '补读失败应保留档案列表错误');
  assert.match(feedback.textContent, /档案列表读取失败/, '稍后核对提示不得覆盖档案列表读取错误');
  assert.doesNotMatch(feedback.textContent, /暂时无法核对较新演绎/, '补读失败后不得改写成较新演绎尚未核对');
  assert.equal(element('#theater-selector-status').textContent, '出错了', '补读失败应保留错误状态');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_check_later_keeps_archive_list_error_feedback():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CHECK_LATER_PRESERVES_ARCHIVE_LOAD_ERROR_SCENARIO)


_CHECK_LATER_PRESERVES_PROGRESS_UNKNOWN_FEEDBACK_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const api = window.__theaterInternals;
  const heldRequest = api.loadMemoryArchives('story_a', undefined, 'selection');
  const heldArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  let promptSettled = false;
  const promptPromise = api.maybePromptMemory();
  promptPromise.then(() => { promptSettled = true; });
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });
  const verifyNewer = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(verifyNewer, 503, { ok: false, reason: 'active_unavailable' });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '较新演绎核对失败后应显示旧档核对弹窗');

  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  await settle();
  assert.equal(promptSettled, true, '选择稍后核对后询问流程应立即收尾');
  assert.equal(element('#theater-modal').hidden, true, '选择稍后核对后应关闭弹窗');

  // 后台仍在等待旧档案读取时，玩家再次选剧且进度读取断线，留下阻塞性的进度未知状态。
  const card = element('#theater-story-list').children[0];
  card.listeners.click.call(card);
  const failedActive = await waitFor(/\/session\/active\?story_id=story_a$/);
  failedActive.resolve(Promise.reject(new Error('network down')));
  await settle();
  assert.match(element('#theater-inline-feedback').textContent, /演绎进度读取失败/, '场景前提：应显示较新的进度读取错误');

  resolveRequest(heldArchives, 200, { ok: true, archives: [] });
  const fallback = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(fallback, 200, { ok: true, archives: [] });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.match(feedback.textContent, /演绎进度读取失败/, '后台档案恢复不得覆盖更新的进度读取错误');
  assert.doesNotMatch(feedback.textContent, /暂时无法核对较新演绎/, '进度状态未知时不得显示稍后核对提示');
  assert.equal(element('#theater-selector-status').textContent, '出错了', '较新的进度错误状态应保留');
  await heldRequest;
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_check_later_keeps_progress_unknown_feedback():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CHECK_LATER_PRESERVES_PROGRESS_UNKNOWN_FEEDBACK_SCENARIO)


_CHECK_LATER_PRESERVES_NEW_START_ERROR_AFTER_RESELECT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  function findPin() {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset && child.dataset.theaterPinSession);
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  // 先制造一条现存档案列表错误，并让它的反馈世代早于稍后核对的决策。
  const pin = findPin();
  assert.ok(pin, '场景前提：应显示可收藏的档案行');
  pin.listeners.click.call(pin);
  const pinRequest = await waitFor(/\/memory\/archive\/pin$/);
  resolveRequest(pinRequest, 200, { ok: true });
  const pinRefresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(pinRefresh, 503, { ok: false, reason: 'archives_unavailable' });
  await settle();
  assert.match(element('#theater-inline-feedback').textContent, /档案列表读取失败/, '场景前提：应保留既有档案列表错误');

  // 后台恢复若立刻补读就会被后续选剧淘汰；先占住一个发布前发出的有效档案读取。
  const api = window.__theaterInternals;
  const heldRequest = api.loadMemoryArchives('story_a', undefined, 'selection');
  const heldArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  const promptPromise = api.maybePromptMemory();
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });
  const verifyNewer = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(verifyNewer, 503, { ok: false, reason: 'active_unavailable' });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '较新演绎核对失败后应显示旧档核对弹窗');

  // 决策时旧档案列表错误仍存在，随后选择稍后核对进入后台恢复（此时会等待发布前的 heldArchives）。
  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  await settle();
  await promptPromise;

  // 玩家重新选择同一剧本：selectStory 直接清空 archiveListError，再完成一次新的档案读取。
  const card = element('#theater-story-list').children[0];
  card.listeners.click.call(card);
  const reselectActive = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(reselectActive, 200, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  const reselectArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(reselectArchives, 200, { ok: true, archives: [] });
  await settle();
  assert.equal(element('#theater-inline-feedback').hidden, true, '重新选剧后旧档案错误应已清空（场景前提）');

  // 玩家重新开始失败：新反馈出现，旧档案列表错误保持为空。
  element('#theater-start-btn').listeners.click();
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '重新开始应弹出确认框');
  element('#theater-modal-confirm').listeners.click();
  const restartActive = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(restartActive, 200, { ok: true, session: null });
  const started = await waitFor(/\/session\/start\?claim_activity=false$/);
  resolveRequest(started, 500, { ok: false, reason: 'start_failed' });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.match(feedback.textContent, /启动演出失败/, '场景前提：应显示新的启动失败反馈');

  // 旧 held 请求返回使后台恢复采纳新的选剧读取成功；不得用旧回执提示覆盖启动失败。
  resolveRequest(heldArchives, 200, { ok: true, archives: [] });
  await settle();
  assert.match(feedback.textContent, /启动演出失败/, '后台档案恢复不得覆盖新的启动失败反馈');
  assert.doesNotMatch(feedback.textContent, /暂时无法核对较新演绎/, '旧档案错误已被选剧清空时不得放行较新演绎提示');
  assert.equal(element('#theater-selector-status').textContent, '出错了', '新的启动失败状态应保留');
  assert.equal(await heldRequest, false, '被后续选剧取代的发布前档案读取应返回失效');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_check_later_does_not_overwrite_start_error_after_reselect():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CHECK_LATER_PRESERVES_NEW_START_ERROR_AFTER_RESELECT_SCENARIO)


_CHECK_LATER_ARCHIVE_FALLBACK_FAILURE_KEEPS_NEW_START_ERROR_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  const promptPromise = api.maybePromptMemory();
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });
  const verifyNewer = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(verifyNewer, 503, { ok: false, reason: 'active_unavailable' });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '较新演绎核对失败后应显示旧档核对弹窗');

  // 选择稍后核对后，后台立即发出档案补读；保持该 503 响应在途。
  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  await settle();
  await promptPromise;
  const fallback = await waitFor(/\/memory\/archives\?story_id=story_a$/);

  // 玩家在补读返回前确认重新开始，开演预检失败显示新反馈。
  element('#theater-start-btn').listeners.click();
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '重新开始应弹出确认框');
  element('#theater-modal-confirm').listeners.click();
  const preflight = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(preflight, 503, { ok: false, reason: 'session_unavailable' });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.match(feedback.textContent, /启动演出失败/, '场景前提：应显示新的开演失败反馈');

  // 旧档案补读随后失败，不得覆盖较新的开演失败提示。
  resolveRequest(fallback, 503, { ok: false, reason: 'archives_unavailable' });
  await settle();
  assert.match(feedback.textContent, /启动演出失败/, '后台档案补读失败不得覆盖新的开演失败反馈');
  assert.doesNotMatch(feedback.textContent, /档案列表读取失败/, '已有更新反馈时不得改写成档案列表读取错误');
  assert.doesNotMatch(feedback.textContent, /暂时无法核对较新演绎/, '补读失败不得显示较新演绎未核对提示');
  assert.equal(element('#theater-selector-status').textContent, '出错了', '新的开演失败状态应保留');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_check_later_keeps_new_start_error_when_archive_fallback_fails():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CHECK_LATER_ARCHIVE_FALLBACK_FAILURE_KEEPS_NEW_START_ERROR_SCENARIO)


_CHECK_LATER_RECOVERY_FAILURE_SURVIVES_ARCHIVE_VIEW_CLEAR_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  function findArchiveControl(datasetKey, sessionId) {
    const archiveNodes = [];
    (function walk(node) {
      for (const child of node.children || []) {
        archiveNodes.push(child);
        walk(child);
      }
    })(element('#theater-memory-list'));
    return archiveNodes.find(child => child.dataset && child.dataset[datasetKey] === sessionId);
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [
    { session_id: 'session_old', revision: 6, episode_status: 'completed', pinned: false },
  ] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  const promptPromise = api.maybePromptMemory();
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });
  const verifyNewer = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(verifyNewer, 503, { ok: false, reason: 'active_unavailable' });
  await settle();
  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  await settle();
  await promptPromise;
  const fallback = await waitFor(/\/memory\/archives\?story_id=story_a$/);

  // 补读在途时打开并关闭已有档案：viewMemoryArchive() 只清空提示，没有发布新反馈。
  const view = findArchiveControl('theaterViewSession', 'session_old');
  assert.ok(view, '场景前提：应显示可查看的档案行');
  view.listeners.click.call(view);
  const viewRequest = await waitFor(/\/memory\/archive\?story_id=story_a&session_id=session_old/);
  resolveRequest(viewRequest, 200, {
    ok: true,
    archive: { story_title: 'Story A', opening: { parts: [] }, turns: [], ending: { title: 'End' } },
  });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '查看档案应打开详情弹窗');
  element('#theater-modal-confirm').listeners.click.call(element('#theater-modal-confirm'));
  await settle();
  assert.equal(element('#theater-modal').hidden, true, '关闭档案详情后应返回列表');

  // 补读随后失败：没有更新的可见反馈，仍应显示档案读取错误。
  resolveRequest(fallback, 503, { ok: false, reason: 'archives_unavailable' });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.equal(feedback.hidden, false, '清空提示不算新反馈，补读失败仍应显示错误');
  assert.match(feedback.textContent, /档案列表读取失败/, '档案读取错误不得因查看档案清空提示而丢失');
  assert.equal(element('#theater-selector-status').textContent, '出错了', '补读失败应显示错误状态');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_check_later_recovery_failure_survives_archive_view_clear():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CHECK_LATER_RECOVERY_FAILURE_SURVIVES_ARCHIVE_VIEW_CLEAR_SCENARIO)


_SAME_VERSION_REPUBLISH_REFRESH_PRESERVES_START_ERROR_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 6,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  let promptSettled = false;
  const promptPromise = api.maybePromptMemory();
  promptPromise.then(() => { promptSettled = true; });
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });

  // 同版本补发已成功并清除了回执，但档案列表刷新仍在途，玩家可以重新开始。
  const refresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  assert.equal(api.state.pendingEnd, null, '场景前提：已发布回执应先清除并恢复操作');
  element('#theater-start-btn').listeners.click();
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '重新开始应弹出确认框');
  element('#theater-modal-confirm').listeners.click();
  const preflight = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(preflight, 503, { ok: false, reason: 'session_unavailable' });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.match(feedback.textContent, /启动演出失败/, '场景前提：应显示重新开始失败反馈');

  // 档案列表刷新随后成功或失败，都不能覆盖较新的开演失败提示。
  __REFRESH_RESOLVE__
  await settle();
  assert.equal(promptSettled, true, '旧回执收尾应在档案刷新返回后结束');
  assert.match(feedback.textContent, /启动演出失败/, '档案刷新收尾不得覆盖较新的开演失败反馈');
  assert.doesNotMatch(feedback.textContent, /本次演绎已记下/, '不得用保存成功或刷新失败提示替换开演错误');
  assert.equal(element('#theater-selector-status').textContent, '出错了', '较新的开演失败状态应保留');
  await promptPromise;
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_same_version_republish_success_refresh_preserves_start_error():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _SAME_VERSION_REPUBLISH_REFRESH_PRESERVES_START_ERROR_SCENARIO.replace(
        "__REFRESH_RESOLVE__",
        "resolveRequest(refresh, 200, { ok: true, archives: [] });",
    ))


def test_selector_same_version_republish_failure_refresh_preserves_start_error():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _SAME_VERSION_REPUBLISH_REFRESH_PRESERVES_START_ERROR_SCENARIO.replace(
        "__REFRESH_RESOLVE__",
        "resolveRequest(refresh, 503, { ok: false, reason: 'archives_unavailable' });",
    ))


_CHECK_LATER_RECONFIRMED_NEWER_ARCHIVE_CANCELS_OLD_PROMPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  const promptPromise = api.maybePromptMemory();
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });
  const verifyNewer = await waitFor(/\/session\/active\?story_id=story_a$/);
  // 发布确认后、旧档核对失败前，后台进入一次仍在途的档案列表刷新。
  const staleRefreshPromise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const staleRefresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(verifyNewer, 503, { ok: false, reason: 'active_unavailable' });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '较新演绎核对失败后应显示旧档核对弹窗');

  // 选择稍后核对后，后台恢复等待该在途档案读取。
  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  await settle();
  await promptPromise;

  // 补读返回前重新选择同一剧本；/active 确认较新的结束回执已记录。
  const card = element('#theater-story-list').children[0];
  assert.ok(card && card.dataset.storyId === 'story_a', '场景前提：应存在可重新选择的 Story A 卡片');
  card.listeners.click.call(card);
  await settle();
  const reselectActive = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(reselectActive, 200, {
    ok: true,
    session: { session_id: 'session_new', status: 'ended', ended_reason: 'completed', revision: 7, lifecycle_revision: 7 },
    end_receipt_id: 'receipt_new',
    archive_status: 'written',
    archive_public_pending: false,
  });
  const reselectArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(reselectArchives, 200, { ok: true, archives: [] });
  await settle();
  assert.equal(api.state.session && api.state.session.session_id, 'session_new', '场景前提：重选后应采用较新会话');
  assert.equal(element('#theater-inline-feedback').hidden, true, '场景前提：重选完成后不应显示旧核对提示');

  // 旧后台档案读取随后成功返回，不得再提示“较新演绎尚未核对”。
  resolveRequest(staleRefresh, 200, { ok: true, archives: [] });
  await settle();
  await staleRefreshPromise;
  const feedback = element('#theater-inline-feedback');
  assert.doesNotMatch(feedback.textContent, /暂时无法核对较新演绎/, '已确认较新演绎记录后不得再提示旧核对');
  assert.equal(feedback.hidden, true, '旧后台核对流程不得重新显示过时提示');
  assert.equal(element('#theater-selector-status').textContent, '就绪', '页面状态应保持就绪');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_check_later_reconfirmed_newer_archive_cancels_old_prompt():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CHECK_LATER_RECONFIRMED_NEWER_ARCHIVE_CANCELS_OLD_PROMPT_SCENARIO)


_ARCHIVE_REFRESH_SUCCESS_PRESERVES_START_PREPARING_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  const initialArchives = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(initialArchives, 503, { ok: false, reason: 'archives_unavailable' });
  await settle();
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();
  const feedback = element('#theater-inline-feedback');
  assert.equal(element('#theater-selector-status').textContent, '出错了', '场景前提：首次档案读取失败应显示错误状态');
  assert.match(feedback.textContent, /档案列表读取失败/, '场景前提：应显示档案列表错误');

  // 后台档案刷新在途时，玩家确认重新开始进入开演预检。
  const api = window.__theaterInternals;
  const refreshPromise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const refresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  element('#theater-start-btn').listeners.click();
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '场景前提：重新开始应弹出确认框');
  element('#theater-modal-confirm').listeners.click();
  await settle();
  const preflight = await waitFor(/\/session\/active\?story_id=story_a$/);
  assert.equal(element('#theater-selector-status').textContent, '正在准备舞台...', '场景前提：预检等待时应显示开演准备状态');
  assert.equal(feedback.hidden, true, '开演开始时应清空旧档案错误提示');

  // 档案刷新成功只更新列表，不能把“正在准备舞台...”改回“就绪”。
  resolveRequest(refresh, 200, { ok: true, archives: [] });
  await settle();
  assert.equal(element('#theater-selector-status').textContent, '正在准备舞台...', '档案刷新成功不得覆盖开演准备状态');
  assert.equal(feedback.hidden, true, '档案刷新成功清理旧错误后不应显示新提示');
  assert.equal(await refreshPromise, true, '档案刷新本身应正常完成');

  resolveRequest(preflight, 503, { ok: false, reason: 'session_unavailable' });
  await settle();
  assert.match(feedback.textContent, /启动演出失败/, '预检失败后应显示开演失败反馈');
  assert.equal(element('#theater-selector-status').textContent, '出错了', '预检失败后应显示错误状态');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_archive_refresh_success_preserves_start_preparing_status():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _ARCHIVE_REFRESH_SUCCESS_PRESERVES_START_PREPARING_SCENARIO)


_SAME_VERSION_REPUBLISH_RELEASES_PROMPT_BEFORE_REFRESH_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 6,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  const promptA = api.maybePromptMemory();
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });

  // 同版本自动补发成功，等待 A 的档案列表刷新期间玩家切到待询问的 B。
  const refreshA = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  const cards = element('#theater-story-list').children;
  assert.equal(cards.length, 2, '场景前提：应显示 A、B 两个剧本');
  cards[1].listeners.click.call(cards[1]);
  await settle();
  const activeB = await waitFor(/\/session\/active\?story_id=story_b$/);
  resolveRequest(activeB, 200, {
    ok: true,
    session: { session_id: 'session_b', status: 'ended', ended_reason: 'completed', revision: 3, lifecycle_revision: 3 },
    end_receipt_id: 'receipt_b',
    archive_status: 'pending',
    archive_request_id: 'archive_b',
  });
  const archivesB = await waitFor(/\/memory\/archives\?story_id=story_b$/);
  resolveRequest(archivesB, 200, { ok: true, archives: [] });
  await settle();

  // B 的询问不应被仍挂在 A 档案刷新上的询问所有权阻塞。
  assert.equal(element('#theater-modal').hidden, false, '切换到 B 后应立即弹出 B 的归档询问');
  assert.match(element('#theater-modal-title').textContent, /是否让 N\.E\.K\.O 记下本次演绎内容/, '应显示 B 的归档询问文案');

  resolveRequest(refreshA, 200, { ok: true, archives: [] });
  await settle();
  await promptA;
  assert.equal(element('#theater-modal').hidden, false, 'A 的刷新收尾不得关闭 B 的归档询问');
  assert.match(element('#theater-modal-title').textContent, /是否让 N\.E\.K\.O 记下本次演绎内容/, 'A 收尾后仍应保留 B 的询问');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_same_version_republish_releases_prompt_before_refresh():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _SAME_VERSION_REPUBLISH_RELEASES_PROMPT_BEFORE_REFRESH_SCENARIO)


_SELECTED_STORY_ENDED_WITHOUT_RECEIPT_CLEARS_OLD_RECEIPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  const endedSession = {
    session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6,
  };
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: endedSession });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  const cards = element('#theater-story-list').children;
  // 其他剧本的待处理回执在重选 Story A 时必须原样保留。
  const receiptB = {
    story_id: 'story_b', session_id: 'session_b_old', revision: 4,
    end_receipt_id: 'receipt_b', archive_status: 'pending', archive_request_id: 'archive_b',
  };
  api.state.pendingEnd = receiptB;
  cards[0].listeners.click.call(cards[0]);
  await settle();
  const activeA1 = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(activeA1, 200, { ok: true, session: endedSession });
  const archivesA1 = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(archivesA1, 200, { ok: true, archives: [] });
  await settle();
  assert.equal(api.state.pendingEnd, receiptB, 'ended 且无新回执时不得清掉其他剧本的旧回执');

  // 同一剧本的旧回执在 /active 确认同一已结束会话已没有归档回执后应清理，且不发送 skip。
  const receiptA = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'pending', archive_request_id: 'archive_old',
  };
  api.state.pendingEnd = receiptA;
  cards[0].listeners.click.call(cards[0]);
  await settle();
  const activeA2 = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(activeA2, 200, { ok: true, session: endedSession });
  const archivesA2 = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(archivesA2, 200, { ok: true, archives: [] });
  await settle();
  assert.equal(api.state.pendingEnd, null, '同一剧本已无服务端结束回执时应清除旧回执');
  assert.equal(requests.some(request => /\/session\/archive\/skip$/.test(request.url)), false, '清理旧回执不得发送跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_selected_story_ended_without_receipt_clears_same_story_old_receipt():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _SELECTED_STORY_ENDED_WITHOUT_RECEIPT_CLEARS_OLD_RECEIPT_SCENARIO)


_CONTINUE_SUCCESS_CANCELS_OLD_PUBLISHED_RECONFIRM_PROMPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  window.removeEventListener = (name, fn) => {
    listeners[name] = (listeners[name] || []).filter(item => item !== fn);
  };
  window.close = () => { window.closed = true; };
  window.opener = { closed: false, posted: [], postMessage(payload) {
    if (payload && payload.action === 'theater:launch-request') {
      window.dispatchEvent({ type: 'message', data: { action: 'theater:launch-ready', launch_id: payload.launch_id } });
    } else {
      this.posted.push(payload);
    }
  } };
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 5,
    end_receipt_id: 'receipt_old', archive_status: 'written',
    public_pending: true, archive_request_id: 'archive_old',
  };
  const promptPromise = api.maybePromptMemory();
  const publish = await waitFor(/\/session\/archive$/);
  resolveRequest(publish, 200, { ok: true });
  const verifyNewer = await waitFor(/\/session\/active\?story_id=story_a$/);
  const staleRefreshPromise = api.loadMemoryArchives('story_a', undefined, 'selection');
  const staleRefresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  resolveRequest(verifyNewer, 503, { ok: false, reason: 'active_unavailable' });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '较新演绎核对失败后应显示旧档核对弹窗');
  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  await settle();
  await promptPromise;

  // 玩家在旧后台补读返回前续演成功：新的活动会话使旧提示失效。
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'user_exit', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  const continueButton = element('#theater-continue-btn');
  continueButton.listeners.click.call(continueButton);
  await settle();
  const resume = await waitFor(/\/session\/resume\?claim_activity=false$/);
  resolveRequest(resume, 200, { ok: true, session: {
    session_id: 'session_old', status: 'active', revision: 7, lifecycle_revision: 7,
  } });
  await settle();
  assert.equal(api.state.session && api.state.session.status, 'active', '场景前提：续演成功后应采用活动会话');
  assert.equal(element('#theater-inline-feedback').hidden, true, '场景前提：续演成功不应产生失败提示');

  resolveRequest(staleRefresh, 200, { ok: true, archives: [] });
  await settle();
  await staleRefreshPromise;
  const feedback = element('#theater-inline-feedback');
  assert.doesNotMatch(feedback.textContent, /较早的演绎已记下/, '续演成功后旧的后台补读不得再显示较新演绎未核对提示');
  assert.equal(feedback.hidden, true, '续演成功后旧后台提示不应覆盖当前页面');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_continue_success_cancels_old_published_reconfirm_prompt():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CONTINUE_SUCCESS_CANCELS_OLD_PUBLISHED_RECONFIRM_PROMPT_SCENARIO)


_END_SAVE_RELEASES_BUSY_BEFORE_ARCHIVE_REFRESH_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  window.opener = { closed: false, posted: [], postMessage(payload) { this.posted.push(payload); } };
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_active', status: 'active', revision: 3, lifecycle_revision: 3, continuation_allowed: true },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  element('#theater-end-btn').listeners.click.call(element('#theater-end-btn'));
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '场景前提：应弹出结束确认框');
  element('#theater-modal-confirm').listeners.click();
  await settle();
  const end = await waitFor(/\/session\/end$/);
  resolveRequest(end, 200, {
    ok: true,
    session: { session_id: 'session_active', status: 'ended', ended_reason: 'completed', revision: 4, lifecycle_revision: 1 },
    end_receipt_id: 'receipt_end', archive_status: 'pending', archive_request_id: 'archive_end',
  });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '场景前提：结束后应弹出归档询问');
  element('#theater-modal-confirm').listeners.click();
  await settle();
  const archive = await waitFor(/\/session\/archive$/);
  resolveRequest(archive, 200, { ok: true, archive_status: 'written', archive_public_pending: false });
  await settle();
  const refresh = await waitFor(/\/memory\/archives\?story_id=story_a$/);
  assert.equal(element('#theater-inline-feedback').hidden, true, '列表刷新在途时先不显示保存成功提示');
  assert.equal(element('#theater-start-btn').disabled, false, '回执结算后不应等待档案列表刷新才解除开始按钮忙碌');
  assert.equal(element('#theater-delete-btn').disabled, false, '回执结算后不应等待档案列表刷新才解除删除按钮忙碌');

  resolveRequest(refresh, 200, { ok: true, archives: [
    { session_id: 'session_active', revision: 4, episode_status: 'completed', pinned: false },
  ] });
  await settle();
  assert.equal(element('#theater-inline-feedback').textContent, '本次演绎已记下。', '列表刷新成功后应显示保存成功提示');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_end_save_releases_busy_before_archive_refresh():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _END_SAVE_RELEASES_BUSY_BEFORE_ARCHIVE_REFRESH_SCENARIO)


_DELETE_CANCEL_RETRIES_BLOCKED_PENDING_RECEIPT_PROMPT_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 6,
    end_receipt_id: 'receipt_old', archive_status: 'pending', archive_request_id: 'archive_old',
  };
  element('#theater-delete-btn').listeners.click.call(element('#theater-delete-btn'));
  const preview = await waitFor(/\/packages\/story_a\/delete-preview$/);
  resolveRequest(preview, 200, { ok: true, active_catgirl_names: [] });
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '场景前提：应弹出删除确认框');
  assert.match(element('#theater-modal-title').textContent, /删除剧本/, '场景前提：确认框应是删除剧本确认');

  // 取消删除解除忙碌后，应补发此前被 busy 拦下的归档询问。
  element('#theater-modal-cancel').listeners.click.call(element('#theater-modal-cancel'));
  await settle();
  assert.equal(api.state.busy, false, '取消删除后应解除忙碌');
  assert.equal(element('#theater-modal').hidden, false, '取消删除后应补弹归档询问');
  assert.match(element('#theater-modal-title').textContent, /是否让 N\.E\.K\.O 记下本次演绎内容/, '应恢复当前待处理回执的归档询问');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_delete_cancel_retries_blocked_pending_receipt_prompt():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _DELETE_CANCEL_RETRIES_BLOCKED_PENDING_RECEIPT_PROMPT_SCENARIO)


_START_FAILURE_REVERIFIES_PENDING_RECEIPT_BEFORE_PROMPTING_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_old', status: 'ended', ended_reason: 'completed', revision: 6, lifecycle_revision: 6 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_old', revision: 6,
    end_receipt_id: 'receipt_old', archive_status: 'pending', archive_request_id: 'archive_old',
  };
  element('#theater-start-btn').listeners.click.call(element('#theater-start-btn'));
  await settle();
  assert.equal(element('#theater-modal').hidden, false, '重新开始应弹出确认框');
  element('#theater-modal-confirm').listeners.click.call(element('#theater-modal-confirm'));
  const preflight = await waitFor(/\/session\/active\?story_id=story_a$/);
  resolveRequest(preflight, 200, { ok: true, session: null });
  const start = await waitFor(/\/session\/start\?claim_activity=false$/);
  resolveRequest(start, 500, { ok: false, reason: 'start_failed' });
  await settle();
  assert.equal(api.state.busy, false, '开演失败后应解除忙碌');
  assert.equal(element('#theater-modal').hidden, true, '回读返回前不得弹出旧回执的归档询问');
  const verify = await waitFor(/\/session\/active\?story_id=story_a$/);
  assert.equal(requests.some(request => /\/session\/archive/.test(request.url)), false, '回读确认前不得向旧回执发送归档请求');
  resolveRequest(verify, 200, {
    ok: true,
    session: { session_id: 'session_new', status: 'active', revision: 0, lifecycle_revision: 0 },
  });
  await settle();
  assert.equal(api.state.session && api.state.session.session_id, 'session_new', '回读结果应采用服务端新会话');
  assert.equal(api.state.pendingEnd, null, '旧回执应随旧会话清除');
  assert.equal(element('#theater-modal').hidden, true, '服务端已开演新会话时不得显示旧回执归档询问');
  assert.equal(requests.some(request => /\/session\/archive/.test(request.url)), false, '不得向已删除旧回执发送归档请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_start_failure_reverifies_pending_receipt_before_prompting():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _START_FAILURE_REVERIFIES_PENDING_RECEIPT_BEFORE_PROMPTING_SCENARIO)


_CONTINUE_FAILURE_REVERIFIES_PENDING_RECEIPT_BEFORE_PROMPTING_SCENARIO = r"""async function run() {
  async function waitFor(pattern) {
    for (let i = 0; i < 40; i += 1) {
      const index = requests.findIndex(request => pattern.test(request.url));
      if (index >= 0) return requests.splice(index, 1)[0];
      await tick();
    }
    assert.fail('缺少请求 ' + pattern);
  }
  function resolveRequest(request, status, data) {
    request.resolve({ status, ok: status < 400, json: async () => data });
  }
  async function settle() {
    for (let i = 0; i < 15; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_paused', status: 'ended', ended_reason: 'user_exit', revision: 3, lifecycle_revision: 1 },
  });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  api.state.session = { session_id: 'session_paused', status: 'ended', ended_reason: 'user_exit', revision: 3, lifecycle_revision: 1 };
  api.state.sessionLoading = false;
  api.state.sessionStatusUnknown = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_paused', revision: 3,
    end_receipt_id: 'receipt_old', archive_status: 'pending', archive_request_id: 'archive_old',
  };
  element('#theater-modal').hidden = true;
  element('#theater-continue-btn').listeners.click.call(element('#theater-continue-btn'));
  const resume = await waitFor(/\/session\/resume\?claim_activity=false$/);
  resolveRequest(resume, 500, { ok: false, reason: 'resume_failed' });
  await settle();
  assert.equal(api.state.busy, false, '续演失败后应解除忙碌');
  assert.equal(element('#theater-modal').hidden, true, '回读返回前不得弹出旧回执的归档询问');
  const verify = await waitFor(/\/session\/active\?story_id=story_a$/);
  assert.equal(requests.some(request => /\/session\/archive/.test(request.url)), false, '回读确认前不得向旧回执发送归档请求');
  resolveRequest(verify, 200, {
    ok: true,
    session: { session_id: 'session_new', status: 'active', revision: 0, lifecycle_revision: 0 },
  });
  await settle();
  assert.equal(api.state.session && api.state.session.session_id, 'session_new', '回读结果应采用服务端新会话');
  assert.equal(api.state.pendingEnd, null, '旧回执应随旧会话清除');
  assert.equal(element('#theater-modal').hidden, true, '服务端已开演新会话时不得显示旧回执归档询问');
  assert.equal(requests.some(request => /\/session\/archive/.test(request.url)), false, '不得向已删除旧回执发送归档请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_continue_failure_reverifies_pending_receipt_before_prompting():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CONTINUE_FAILURE_REVERIFIES_PENDING_RECEIPT_BEFORE_PROMPTING_SCENARIO)

_CAST_FOREIGN_PENDING_RECEIPT_SURVIVES_ANOTHER_CAST_RETURN_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  const stories = [{ story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} }];
  // 前提：另一个窗口已经把选角改到 C，本页按 C 恢复剧本。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_c' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '别的猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: stories });
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: stories });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  // B 的演绎已经结束、回执待处理：页面还留着它，而它属于 B，不属于现在的 C。
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_b', revision: 6,
    end_receipt_id: 'receipt_b', archive_status: 'pending', archive_request_id: 'archive_b',
    character_id: 'cast_b',
  };
  api.state.session = null;
  const returned = api.selectStory('story_a', true);
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  // 按 C 读不到会话，但回执属于 B：必须按 B 回读一次确认，不能直接当成已结算。
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_b', character_id: 'cast_b', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_b',
    archive_status: 'pending',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await returned;
  await settle();
  assert.ok(api.state.pendingEnd, '按新选角读不到会话时不得丢掉另一个角色的待处理回执');
  assert.equal(api.state.pendingEnd.end_receipt_id, 'receipt_b', '保留的必须是原来那份回执');
  assert.equal(api.state.pendingEnd.character_id, 'cast_b', '回执仍归属结束它那场演绎的角色');
  assert.doesNotMatch(
    element('#theater-modal-confirm').textContent, /记下本次演绎/, '页面绑定 C 时不得按 B 的回执弹出保存/跳过',
  );

  // 选角回到 B：页面按 B 重拉列表与进度，回执仍在，仍会询问是否写入记忆。
  api.state.castCharacterId = 'cast_b';
  const reloaded = api.loadStories('story_a');
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: stories });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_b', character_id: 'cast_b', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_b',
    archive_status: 'pending',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await reloaded;
  await settle();
  assert.equal(api.state.pendingEnd && api.state.pendingEnd.end_receipt_id, 'receipt_b', '回到 B 后回执仍待处理');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/, '回到 B 后要重新询问是否写入记忆');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

def test_selector_keeps_a_foreign_cast_pending_receipt_when_its_cast_returns():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CAST_FOREIGN_PENDING_RECEIPT_SURVIVES_ANOTHER_CAST_RETURN_SCENARIO)

_CAST_FOREIGN_PENDING_RECEIPT_KEEPS_THE_MARKET_ENTRY_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  const stories = [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_d', title: 'Story D', revision: 1, display_intro: {} },
  ];
  // 前提：页面绑定 C，B 在 story_a 结束演绎后投递了结束通知。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_c' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '别的猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: stories });
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: stories });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  window.location.assign = url => { window.__marketTarget = url; };
  window.close = () => { window.__closed = true; };
  // B 的待处理回执留在页面上，但它不属于当前登台的 C。
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_b', revision: 6,
    end_receipt_id: 'receipt_b', archive_status: 'pending', archive_request_id: 'archive_b',
    character_id: 'cast_b',
  };
  api.state.session = null;
  element('#theater-market-btn').listeners.click();
  assert.equal(window.__marketTarget, '/theater?market=browse', '异角色回执不得挡住当前角色的「更多剧本」入口');
  window.dispatchEvent({
    type: 'message',
    origin: 'https://local.test',
    data: { action: 'theater:market-opened', schema: 'neko.theater.interpage.v1' },
  });
  assert.equal(window.__closed, true, '异角色回执不得让空闲窗口拒绝市场关窗');

  // 当前角色自己的待处理回执仍必须挡住跳转与关窗：那份选择还没做。
  window.__marketTarget = null;
  window.__closed = false;
  api.state.pendingEnd = {
    story_id: 'story_a', session_id: 'session_c', revision: 3,
    end_receipt_id: 'receipt_c', archive_status: 'pending', archive_request_id: 'archive_c',
    character_id: 'cast_c',
  };
  element('#theater-market-btn').listeners.click();
  assert.equal(window.__marketTarget, null, '自己角色的待处理回执仍必须挡住市场入口');
  window.dispatchEvent({
    type: 'message',
    origin: 'https://local.test',
    data: { action: 'theater:market-opened', schema: 'neko.theater.interpage.v1' },
  });
  assert.equal(window.__closed, false, '自己角色的待处理回执仍必须挡住市场关窗');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_FOREIGN_RECHECK_CLEARS_ONLY_THE_CONFIRMED_NO_SESSION_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  const stories = [{ story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} }];
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_c' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '别的猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: stories });
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: stories });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  const foreignReceipt = {
    story_id: 'story_a', session_id: 'session_b', revision: 6,
    end_receipt_id: 'receipt_b', archive_status: 'pending', archive_request_id: 'archive_b',
    character_id: 'cast_b',
  };
  // 页面上残留 B 那场已结束的会话视图（切到 C 后没有被清掉），待处理回执也属于 B。
  api.state.session = { session_id: 'session_b', character_id: 'cast_b', status: 'ended', revision: 6 };
  api.state.pendingEnd = Object.assign({}, foreignReceipt);

  // 一：await 期间世代变了（玩家又切了剧本）。此时不得按旧结论清会话视图。
  const staleEpoch = api.reverifyAndPromptPendingMemory(api.characterEpoch, 'story_a', 'session_b', api.selectionEpoch);
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  api.bumpSelectionEpoch();
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_b', character_id: 'cast_b', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_b',
    archive_status: 'pending',
  });
  await staleEpoch;
  await settle();
  assert.equal(api.state.session && api.state.session.session_id, 'session_b', '世代已变时不得清掉会话视图');
  assert.equal(api.state.pendingEnd && api.state.pendingEnd.end_receipt_id, 'receipt_b', '世代已变时不得改写回执');

  // 二：世代未变、按 C 确认没有会话、按 B 复核回执仍待处理：会话视图必须清掉，回执保留。
  const confirmed = api.reverifyAndPromptPendingMemory(api.characterEpoch, 'story_a', 'session_b', api.selectionEpoch);
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_b', character_id: 'cast_b', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_b',
    archive_status: 'pending',
  });
  await confirmed;
  await settle();
  assert.equal(api.state.session, null, '按当前绑定确认没有会话后，残留的旧会话视图必须清掉');
  assert.equal(api.state.pendingEnd && api.state.pendingEnd.end_receipt_id, 'receipt_b', 'B 的待处理回执仍要保留');
  assert.equal(api.state.pendingEnd.character_id, 'cast_b', '回执仍归属结束它那场演绎的角色');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_foreign_recheck_only_clears_a_confirmed_absent_session():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CAST_FOREIGN_RECHECK_CLEARS_ONLY_THE_CONFIRMED_NO_SESSION_SCENARIO)


def test_selector_keeps_the_market_entry_usable_with_a_foreign_cast_pending_receipt():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CAST_FOREIGN_PENDING_RECEIPT_KEEPS_THE_MARKET_ENTRY_SCENARIO)


_CAST_PENDING_END_CANDIDATE_OF_ANOTHER_STORY_SURVIVES_SELECTION_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  const stories = [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 1, display_intro: {} },
  ];
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: stories });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  // 忙碌态（例如正在导入 story_b）里收到 story_a 的结束通知：候选回执挂在 pendingEndSelection
  // 上等解除忙碌，此刻 selectStory('story_b', true) 正在读另一个剧本。
  api.state.busy = true;
  window.dispatchEvent({
    type: 'message',
    origin: 'https://local.test',
    data: {
      action: 'theater:post-end', schema: 'neko.theater.interpage.v1',
      story_id: 'story_a', session_id: 'session_a', end_receipt_id: 'receipt_a',
    },
  });
  assert.equal(api.state.pendingEnd && api.state.pendingEnd.end_receipt_id, 'receipt_a', '候选回执应先写入 pendingEnd');
  const switching = api.selectStory('story_b', true);
  await respond(/\/session\/active\?story_id=story_b$/, { ok: true, session: null });
  await drain(/\/memory\/archives\?story_id=story_b$/, { ok: true, archives: [] });
  await switching;
  await settle();
  assert.equal(
    api.state.pendingEnd && api.state.pendingEnd.end_receipt_id, 'receipt_a',
    '读别的剧本不得把 story_a 的候选回执清空',
  );
  assert.equal(api.state.pendingEnd.candidate, true, '候选标记要保留，解除忙碌后才按它回去核对');

  // 解除忙碌后回到 story_a：服务端确认回执仍待处理，询问必须照常出现。
  api.state.busy = false;
  const returning = api.selectStory('story_a');
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
  });
  await drain(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await returning;
  await settle();
  assert.equal(api.state.pendingEnd && api.state.pendingEnd.end_receipt_id, 'receipt_a', '回到 story_a 后回执仍待处理');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/, '回到 story_a 后要询问是否写入记忆');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_keeps_another_storys_candidate_receipt_while_reading_a_selected_story():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CAST_PENDING_END_CANDIDATE_OF_ANOTHER_STORY_SURVIVES_SELECTION_SCENARIO)


_DEFAULT_PATH_PENDING_RECEIPT_WITH_SESSION_CHARACTER_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  // 开关关闭（或跟随当前角色）：页面不记选角，列表与进度都按当前角色走，
  // 但服务端仍会在这场的会话里写明它自己的角色。
  await respond(/\/cast\/state$/, { ok: true, enabled: false, character_id: '' });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', current_character: true, stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', character_id: 'cat_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  // 当前角色自己的已结束演绎：仍要询问是否写入记忆，回执不得被当成别的角色而跳过。
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/, '当前角色的已结束演绎仍要询问');
  element('#theater-modal-confirm').listeners.click();
  await respond(/\/session\/archive$/, { ok: true });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  assert.match(element('#theater-inline-feedback').textContent, /已记下/, '确认后要照常提交归档');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_prompts_for_a_current_character_receipt_that_names_its_session_character():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _DEFAULT_PATH_PENDING_RECEIPT_WITH_SESSION_CHARACTER_SCENARIO)


_CAST_FOREIGN_PENDING_RECEIPT_SURVIVES_INCONCLUSIVE_RECHECK_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  async function settle() {
    for (let i = 0; i < 12; i += 1) await tick();
  }
  async function respondWith(pattern, status, data) {
    for (let i = 0; i < 8 && !requests.some(request => pattern.test(request.url)); i += 1) await tick();
    const index = requests.findIndex(request => pattern.test(request.url));
    assert.ok(index >= 0, '应当发出请求 ' + pattern);
    const [request] = requests.splice(index, 1);
    request.resolve({ status: status, ok: status < 400, json: async () => data });
    await tick(); await tick(); await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  const stories = [{ story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} }];
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_c' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '别的猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: stories });
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: stories });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  const foreignReceipt = () => ({
    story_id: 'story_a', session_id: 'session_b', revision: 6,
    end_receipt_id: 'receipt_b', archive_status: 'pending', archive_request_id: 'archive_b',
    character_id: 'cast_b',
  });
  api.state.pendingEnd = foreignReceipt();
  api.state.session = null;

  // 按回执自己的角色回读时，服务端可能因为选角已切走而返回冲突，或因内部错误返回 5xx：
  // 这两种都只说明「现在读不到」，不能当成回执已结算而清掉本地候选。
  const first = api.selectStory('story_a', true);
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await respondWith(/\/session\/active\?story_id=story_a&character_id=cast_b$/, 409, {
    ok: false, reason: 'numeric_cast_character_mismatch',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await first;
  await settle();
  assert.ok(api.state.pendingEnd, '409 回读失败不得清掉别的角色的待处理回执');
  assert.equal(api.state.pendingEnd.end_receipt_id, 'receipt_b', '冲突响应后保留的必须是原来那份回执');
  assert.equal(api.state.pendingEnd.character_id, 'cast_b', '回执仍归属结束它那场演绎的角色');

  api.state.castCharacterId = 'cast_c';
  const second = api.selectStory('story_a', true);
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await respondWith(/\/session\/active\?story_id=story_a&character_id=cast_b$/, 503, { ok: false, reason: 'numeric_session_unavailable' });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await second;
  await settle();
  assert.ok(api.state.pendingEnd, '5xx 回读失败不得清掉别的角色的待处理回执');
  assert.equal(api.state.pendingEnd.end_receipt_id, 'receipt_b', '服务端错误后保留的必须是原来那份回执');
  assert.doesNotMatch(
    element('#theater-modal-confirm').textContent, /记下本次演绎/, '页面绑定 C 时不得按 B 的回执弹出保存/跳过',
  );

  // 服务端恢复后，回到 B 仍能按这份本地回执弹出询问。
  api.state.castCharacterId = 'cast_b';
  const reloaded = api.loadStories('story_a');
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: stories });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_b', character_id: 'cast_b', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_b',
    archive_status: 'pending',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await reloaded;
  await settle();
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/, '服务端恢复后仍要询问是否写入记忆');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_keeps_a_foreign_cast_pending_receipt_when_its_recheck_is_inconclusive():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CAST_FOREIGN_PENDING_RECEIPT_SURVIVES_INCONCLUSIVE_RECHECK_SCENARIO)


_CAST_POST_END_NOTICE_CARRIES_ITS_OWN_CHARACTER_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  async function settle() {
    for (let i = 0; i < 14; i += 1) await tick();
  }
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  const stories = [{ story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} }];
  // 前提：本页绑定 C 且没有会话（例如刚关掉选角或选了「跟随当前角色」）。
  await respond(/\/cast\/state$/, { ok: true, enabled: true, character_id: 'cast_c' });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '别的猫娘' },
  ] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: stories });
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: stories });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  await settle();

  const api = window.__theaterInternals;
  assert.equal(api.state.session, null, '场景前提：本页没有会话可以推断角色');
  // 本体结束 B 的演绎后经真实入口发来的通知：回执自带这一场的角色。
  window.dispatchEvent({
    type: 'message',
    origin: window.location.origin,
    data: {
      action: 'theater:post-end', schema: 'neko.theater.interpage.v1', message_id: 'msg_post_end',
      story_id: 'story_a', session_id: 'session_b', revision: 6,
      end_receipt_id: 'receipt_b', archive_request_id: 'archive_b', character_id: 'cast_b',
    },
  });
  await settle();
  assert.ok(api.state.pendingEnd, '结束通知必须落到待处理回执上');
  assert.equal(api.state.pendingEnd.character_id, 'cast_b', '回执的身份必须来自通知自己，而不是本页绑定的角色');
  assert.equal(api.state.pendingEnd.candidate, true, '结束通知建立的是候选回执');
  // 通知到达后本页会按 C 读一次进度，再按回执自己的角色回读；两次都不能把候选当成 C 的。
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, {
    ok: true,
    session: { session_id: 'session_b', character_id: 'cast_b', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_b',
    archive_status: 'pending',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await settle();
  assert.equal(api.state.pendingEnd && api.state.pendingEnd.end_receipt_id, 'receipt_b', '回执仍待处理');
  assert.doesNotMatch(
    element('#theater-modal-confirm').textContent, /记下本次演绎/, '页面绑定 C 时不得按 B 的回执弹出保存/跳过',
  );
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


def test_selector_takes_the_post_end_notice_character_and_not_the_page_cast():
    _run_node(_EXPOSED_SELECTOR_HARNESS + _CAST_POST_END_NOTICE_CARRIES_ITS_OWN_CHARACTER_SCENARIO)
