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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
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

_CAST_LOADING = r"""
  docListeners.DOMContentLoaded();
  // 开关读取先返回：记忆中的登台角色随列表、进度、档案和开始请求一起发送（#4548）。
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

_CAST_STALE_READ_SCENARIO = "async function run() {\n" + _RESPOND_SAVE + r"""
  docListeners.DOMContentLoaded();
  // 开关读取尚未返回时用户打开开关；旧读取随后带着关闭状态返回，不能覆盖这次保存，也不能让保存误报失败。
  const toggle = element('#theater-cast-toggle');
  for (let i = 0; i < 3; i += 1) await tick();
  toggle.checked = true;
  // 浏览器把监听器里的 this 绑定到控件本身；夹具需显式绑定，否则读到的是监听器表。
  toggle.listeners.change.call(toggle);
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  assert.equal(toggle.checked, true, '保存期间返回的旧读取不得改写开关');
  assert.equal(toggle.disabled, true, '保存期间开关保持停用');
  await respondSave(200, { ok: true, enabled: true, character_id: '' });
  assert.equal(toggle.checked, true, '保存成功后开关保持打开');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /保存失败/);
  // 首次读取在保存开始前被作废：保存结束后补读一次，下拉框才有已安装角色可选。
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: '', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.match(element('#theater-cast-select').textContent, /新猫娘/);
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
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


_CAST_EMPTY_LIST_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  // 没有已安装剧本：列表先返回且为空，开关读取随后带回记住的登台角色。
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  // 列表虽然为空，但已经按当前角色提交过，必须按登台角色重读，否则页面绑定与下拉框错位。
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  assert.ok(!requests.some(r => /character_id=cat_a/.test(r.url)), '重读不得再用当前角色');
  assert.equal(element('#theater-inline-feedback').hidden, true, '按登台角色重读不得报错');
  // 详情区随空列表隐藏，但选角控件不在详情区里，仍保持可见且可用。
  assert.equal(element('#theater-detail-content').hidden, true, '空列表应隐藏详情区');
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  assert.equal(toggle.hidden, false, '空列表时选角开关仍应可见');
  assert.equal(toggle.disabled, false, '空列表时选角开关仍应可操作');
  assert.equal(toggle.checked, true);
  assert.equal(select.hidden, false, '空列表时登台角色下拉仍应可见');
  assert.equal(select.disabled, false, '空列表时登台角色下拉仍应可操作');
  assert.equal(select.value, 'cast_b');
  // 没有已安装剧本时切换语言，选角下拉里的“跟随当前角色”选项也必须随语言更新。
  window.t = key => 'EN:' + key;
  window.dispatchEvent({ type: 'localechange' });
  assert.match(select.textContent, /EN:theater\.castFollowCurrent/, '空列表时语言就绪也应刷新选角下拉文案');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

_CAST_BINDING_PENDING_GATES_ACTIONS_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  // 首次选角读取尚未返回：列表先按当前角色加载完成，也不能提前开演或操作依赖绑定的控件。
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  const toggle = element('#theater-cast-toggle');
  const start = element('#theater-start-btn');
  assert.equal(toggle.disabled, true, '选角设置未确认前不得操作选角开关');
  assert.equal(start.disabled, true, '选角设置未确认前不得开始演绎');
  const beforeClick = requests.length;
  start.listeners.click();
  await tick(); await tick();
  assert.equal(requests.length, beforeClick, '控件停用时点击也不得按未确认绑定发起请求');
  // 服务端确认关闭选角：按当前角色绑定开演重新可用。
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  assert.equal(toggle.disabled, false, '服务端确认关闭选角后开关应可用');
  assert.equal(start.disabled, false, '服务端确认关闭选角后开始按钮应可用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

_CAST_READ_DURING_SAVE_SCENARIO = "async function run() {\n" + _CAST_LOADING + _RESPOND_SAVE + r"""
  // 保存期间切了猫娘：这次读取在 POST 返回前完成，带回的是保存前的绑定，不得写回页面。
  select.value = 'cast_c';
  select.listeners.change.call(select);
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(select.value, 'cast_c', '保存期间完成的读取不得改写页面绑定');
  await respondSave(200, { ok: true, enabled: true, character_id: 'cast_c' });
  assert.equal(select.value, 'cast_c', '保存成功后页面保持提交值');
  assert.ok(requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)), '保存成功后按新角色重读列表');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_DURING_SAVE_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  // 保存期间切了猫娘：切换发出的读取被保存作废，保存收尾必须再读一次，否则下拉仍列着切换前的角色，
  // 新的当前角色要刷新页面才能选。
  const isRead = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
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
  // 切换发出的读取在保存期间返回：作废，不得按它改写列表。
  await settle(isRead, 200, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  await settle(isSave, 200, { ok: true, enabled: true, character_id: 'cast_c' });
  // 保存收尾先按新绑定重载剧本：把沿途的非选项请求都应掉，直到补读出现。
  for (let i = 0; i < 20; i += 1) {
    if (requests.some(isRead)) break;
    const index = requests.findIndex(request => !/\/cast\/options$/.test(request.url));
    if (index < 0) { await tick(); continue; }
    const [request] = requests.splice(index, 1);
    request.resolve({ status: 200, ok: true, json: async () => ({ ok: true, session: null, stories: [], archives: [] }) });
    await tick();
  }
  assert.ok(requests.some(isRead), '保存期间切了角色后必须再读一次选项');
  await settle(isRead, 200, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_a', name: '测试猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  assert.match(element('#theater-cast-select').textContent, /测试猫娘/, '补读必须把新的可登台角色列出来');
  assert.equal(element('#theater-cast-select').value, 'cast_c', '补读带回的绑定应落到下拉框');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_LATE_SWITCH_READ_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  // 切换发出的读取晚于保存收尾才返回：补读需求要在发起读取时就记下，否则它返回时保存已经结束，
  // 那个「保存中」的条件不再成立，下拉就一直停在切换前的列表。
  const isRead = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
  const isSave = request => /\/cast\/options$/.test(request.url) && request.options.method === 'POST';
  function readIndexes() {
    return requests.map((request, index) => (isRead(request) ? index : -1)).filter(index => index >= 0);
  }
  async function settleAt(index, status, data) {
    const [request] = requests.splice(index, 1);
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  async function settle(predicate, status, data) {
    for (let i = 0; i < 8 && !requests.some(predicate); i += 1) await tick();
    const index = requests.findIndex(predicate);
    assert.ok(index >= 0, '缺少预期的请求');
    await settleAt(index, status, data);
  }
  select.value = 'cast_c';
  select.listeners.change.call(select);
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  assert.equal(readIndexes().length, 1, '切换应发出一次读取');
  // 切换那次读取先挂着：保存先结束。
  await settle(isSave, 200, { ok: true, enabled: true, character_id: 'cast_c' });
  for (let i = 0; i < 60 && readIndexes().length < 2; i += 1) {
    const index = requests.findIndex(request => !/\/cast\/options$/.test(request.url));
    if (index < 0) { await tick(); await tick(); continue; }
    const [request] = requests.splice(index, 1);
    request.resolve({ status: 200, ok: true, json: async () => ({ ok: true, session: null, stories: [], archives: [] }) });
    await tick();
  }
  assert.equal(readIndexes().length, 2, '保存收尾时必须补读一次，即使切换那次读取还没回来');
  // 补读先返回：新的可登台角色进入下拉。
  await settleAt(readIndexes()[1], 200, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_a', name: '测试猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  assert.match(element('#theater-cast-select').textContent, /测试猫娘/);
  // 切换那次读取最后才返回：过期，不得把列表改回切换前的样子。
  await settleAt(readIndexes()[0], 200, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  assert.match(element('#theater-cast-select').textContent, /测试猫娘/, '晚返回的切换读取不得覆盖补读结果');
  assert.equal(element('#theater-cast-select').value, 'cast_c');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""

_CAST_EARLY_READ_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  // 保存前发出的读取在保存期间返回：它带回来的同样是保存前的旧值，作废时必须留下补读需求，
  // 否则保存收尾只看 castOptionsLoaded 已为真就不再补读，下拉停在旧列表。
  const isRead = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
  const isSave = request => /\/cast\/options$/.test(request.url) && request.options.method === 'POST';
  async function settle(predicate, status, data) {
    for (let i = 0; i < 8 && !requests.some(predicate); i += 1) await tick();
    const index = requests.findIndex(predicate);
    assert.ok(index >= 0, '缺少预期的请求');
    const [request] = requests.splice(index, 1);
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  // 读取先发出（保存还没开始），挂在半空。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  assert.ok(requests.some(isRead), '切换应发出一次读取');
  // 保存开始后它才返回：作废，但作废要留下补读需求。
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await settle(isRead, 200, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(select.value, 'cast_c', '保存期间返回的旧读取不得改写页面绑定');
  await settle(isSave, 200, { ok: true, enabled: true, character_id: 'cast_c' });
  for (let i = 0; i < 60; i += 1) {
    if (requests.some(isRead)) break;
    const index = requests.findIndex(request => !/\/cast\/options$/.test(request.url));
    if (index < 0) { await tick(); await tick(); continue; }
    const [request] = requests.splice(index, 1);
    request.resolve({ status: 200, ok: true, json: async () => ({ ok: true, session: null, stories: [], archives: [] }) });
    await tick();
  }
  assert.ok(requests.some(isRead), '保存收尾必须补读一次，即使那次读取发起于保存之前');
  await settle(isRead, 200, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_a', name: '测试猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  assert.match(element('#theater-cast-select').textContent, /测试猫娘/, '补读必须把新的可登台角色列出来');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_READ_AFTER_SAVE_SCENARIO = "async function run() {\n" + _CAST_LOADING + r"""
  // 保存前发出的读取在保存收尾之后才返回：返回时 castSaveInFlight 已为 false，作废分支的条件不成立，
  // 补读需求只能在保存开始时按「还挂着的读取」记下，否则列表停在切换前的角色。
  const isRead = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
  const isSave = request => /\/cast\/options$/.test(request.url) && request.options.method === 'POST';
  async function settle(predicate, status, data) {
    for (let i = 0; i < 8 && !requests.some(predicate); i += 1) await tick();
    const index = requests.findIndex(predicate);
    assert.ok(index >= 0, '缺少预期的请求');
    const [request] = requests.splice(index, 1);
    request.resolve({ status, ok: status < 400, json: async () => data });
    for (let i = 0; i < 6; i += 1) await tick();
  }
  // 读取先发出（保存还没开始），把它移出队列单独控制返回时机。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  const readIndex = requests.findIndex(isRead);
  assert.ok(readIndex >= 0, '切换应发出一次读取');
  const [staleRead] = requests.splice(readIndex, 1);
  // 保存开始并整个结束，此时那次读取还挂着。
  select.value = 'cast_c';
  select.listeners.change.call(select);
  await settle(isSave, 200, { ok: true, enabled: true, character_id: 'cast_c' });
  for (let i = 0; i < 60; i += 1) {
    if (requests.some(isRead)) break;
    const index = requests.findIndex(request => !/\/cast\/options$/.test(request.url));
    if (index < 0) { await tick(); await tick(); continue; }
    const [request] = requests.splice(index, 1);
    request.resolve({ status: 200, ok: true, json: async () => ({ ok: true, session: null, stories: [], archives: [] }) });
    await tick();
  }
  assert.ok(requests.some(isRead), '保存收尾必须补读一次，即使那次读取晚于收尾才返回');
  await settle(isRead, 200, { ok: true, enabled: true, character_id: 'cast_c', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_a', name: '测试猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] });
  assert.match(element('#theater-cast-select').textContent, /测试猫娘/);
  // 保存前那次读取最后才返回：过期，不得把列表改回保存前的样子。
  staleRead.resolve({ status: 200, ok: true, json: async () => ({ ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
    { character_id: 'cast_c', name: '三号猫娘' },
  ] }) });
  for (let i = 0; i < 6; i += 1) await tick();
  assert.match(element('#theater-cast-select').textContent, /测试猫娘/, '保存收尾后才返回的旧读取不得覆盖补读结果');
  assert.equal(element('#theater-cast-select').value, 'cast_c');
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


_CAST_PUBLIC_PENDING_RECEIPT_SCENARIO = r"""async function run() {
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
    archive_status: 'written',
    archive_request_id: 'archive_a',
    archive_public_pending: true,
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  // 刷新时摘要已确认写入、只缺本地冷档发布：页面应自动用同一回执补发，不弹询问也不重发摘要。
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const publishIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(publishIndex >= 0, '刷新后应自动补发未发布的冷档');
  assert.doesNotMatch(element('#theater-modal-confirm').textContent, /记下本次演绎/, '摘要已写入时不得再次询问');
  assert.equal(toggle.disabled, true, '补发期间选角控件保持停用');
  const [publish] = requests.splice(publishIndex, 1);
  const payload = JSON.parse(publish.options.body);
  assert.equal(payload.story_id, 'story_a');
  assert.equal(payload.session_id, 'session_a');
  assert.equal(payload.revision, 6);
  assert.equal(payload.end_receipt_id, 'receipt_a');
  assert.equal(payload.archive_request_id, 'archive_a');
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  for (let i = 0; i < 6; i += 1) await tick();
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  assert.equal(toggle.disabled, false, '补发完成后开关恢复可用');
  assert.equal(select.disabled, false, '补发完成后下拉框恢复可用');
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '不得发送跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_PUBLIC_PENDING_RECEIPT_LIST_FAILURE_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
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
    archive_status: 'written',
    archive_request_id: 'archive_a',
    archive_public_pending: true,
  });
  // 档案列表读取失败：选中的剧本与待发布回执仍然有效，补发不能被这个错误挡住。
  for (let i = 0; i < 12 && !requests.some(r => /\/memory\/archives\?/.test(r.url)); i += 1) await tick();
  const listIndex = requests.findIndex(r => /\/memory\/archives\?/.test(r.url));
  assert.ok(listIndex >= 0, '应当发出档案列表请求');
  const [listFail] = requests.splice(listIndex, 1);
  listFail.resolve({ status: 503, ok: false, json: async () => ({ ok: false }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const publishIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(publishIndex >= 0, '档案列表失败时仍应自动补发冷档');
  assert.match(element('#theater-inline-feedback').textContent, /演绎进度读取失败/, '列表错误仍应显示');
  assert.equal(element('#theater-inline-feedback').hidden, false, '列表错误必须保持可见');
  assert.doesNotMatch(element('#theater-modal-confirm').textContent, /记下本次演绎/, '摘要已写入时不得再次询问');
  const [publish] = requests.splice(publishIndex, 1);
  const payload = JSON.parse(publish.options.body);
  assert.equal(payload.end_receipt_id, 'receipt_a');
  assert.equal(payload.archive_request_id, 'archive_a');
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/memory\/archives\?/.test(r.url)); i += 1) await tick();
  const refreshIndex = requests.findIndex(r => /\/memory\/archives\?/.test(r.url));
  assert.ok(refreshIndex >= 0, '补发完成后应刷新档案列表');
  const [refreshFail] = requests.splice(refreshIndex, 1);
  refreshFail.resolve({ status: 503, ok: false, json: async () => ({ ok: false }) });
  for (let i = 0; i < 8; i += 1) await tick();
  assert.equal(toggle.disabled, false, '补发完成后开关必须恢复可用');
  assert.equal(select.disabled, false, '补发完成后下拉框必须恢复可用');
  assert.match(element('#theater-inline-feedback').textContent, /本次演绎已记下，但档案列表刷新失败/, '列表读取失败应单独提示刷新失败，保留已保存结果');
  assert.equal(element('#theater-inline-feedback').hidden, false, '刷新失败时错误反馈必须保持可见');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '不得发送跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ARCHIVE_WRITTEN_TRANSITION_SCENARIO = r"""async function run() {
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
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const firstIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(firstIndex >= 0, '玩家确认后应发出归档请求');
  const [firstArchive] = requests.splice(firstIndex, 1);
  const firstPayload = JSON.parse(firstArchive.options.body);
  firstArchive.resolve({ status: 502, ok: false, json: async () => ({
    ok: false,
    reason: 'numeric_archive_memory_failed',
    archive_status: 'written',
    archive_public_pending: true,
  }) });
  // 摘要已写入、只缺冷档发布：放弃会 409 的保存/跳过询问，直接用同一回执补发冷档。
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const retryIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(retryIndex >= 0, 'written 回执应自动转入冷档补发');
  assert.equal(element('#theater-modal').hidden, true, '转入补发后不得继续显示保存/跳过询问');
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


_CAST_FORGET_CONFIRM_SCENARIO = r"""async function run() {
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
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


_CAST_READ_ORDER_SCENARIO = r"""async function run() {
  // 两次读取都按 URL 相同发出：后发出的那次才算数，先发出、后返回的那次必须作废。
  function castReadIndexes() {
    return requests.map((request, index) => (/\/cast\/options$/.test(request.url) ? index : -1))
      .filter(index => index >= 0);
  }
  function resolveAt(index, data) {
    const [request] = requests.splice(index, 1);
    request.resolve({ status: 200, ok: true, json: async () => data });
    return tick().then(() => tick()).then(() => tick());
  }
  docListeners.DOMContentLoaded();
  await tick(); await tick();
  window.dispatchEvent({ type: 'message', origin: 'https://local.test', data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  assert.equal(castReadIndexes().length, 2, '首次读取与切换后的读取都应在途');
  // 后发出的读取先返回：开关打开并记住 cast_b。
  await resolveAt(castReadIndexes()[1], { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(element('#theater-cast-toggle').checked, true, '后发出的读取应当生效');
  // 先发出的读取随后返回，内容仍是关闭：不得把页面改回旧值。
  await resolveAt(castReadIndexes()[0], { ok: true, enabled: false, character_id: '', characters: [] });
  assert.equal(element('#theater-cast-toggle').checked, true, '晚到的旧读取不得把开关改回关闭');
  assert.equal(element('#theater-cast-select').value, 'cast_b', '晚到的旧读取不得清空已记住的登台角色');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_PREVIOUS_CHARACTER_READ_SCENARIO = r"""async function run() {
  // 上一个角色世代发出的读取不得改写页面绑定：切到 B 时服务端以 B 为当前角色、带回空选择，
  // 再切到 C 时读取失败（不推进已应用序号），B 的旧读取晚到也不能清空页面。
  function castReadIndexes() {
    return requests.map((request, index) => (/\/cast\/options$/.test(request.url) ? index : -1))
      .filter(index => index >= 0);
  }
  function settleAt(index, response) {
    const [request] = requests.splice(index, 1);
    request.resolve(response);
    return tick().then(() => tick()).then(() => tick());
  }
  docListeners.DOMContentLoaded();
  await tick(); await tick();
  await settleAt(castReadIndexes()[0], { status: 200, ok: true, json: async () => ({
    ok: true, enabled: true, character_id: 'cast_b', characters: [{ character_id: 'cast_b', name: '新猫娘' }],
  }) });
  assert.equal(element('#theater-cast-select').value, 'cast_b', '首次读取应绑定登台角色');
  // 切到 B：这次读取会带回空选择。
  window.dispatchEvent({ type: 'message', origin: 'https://local.test', data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  // 再切到 C：这次读取失败，已应用序号不会前进。
  window.dispatchEvent({ type: 'message', origin: 'https://local.test', data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  assert.equal(castReadIndexes().length, 2, '两次切换各应发出一次读取');
  await settleAt(castReadIndexes()[1], { status: 503, ok: false, json: async () => ({ ok: false }) });
  // B 的旧读取此时才返回：它属于上一个角色世代，结果不得被采用。
  await settleAt(castReadIndexes()[0], { status: 200, ok: true, json: async () => ({
    ok: true, enabled: true, character_id: '', characters: [{ character_id: 'cast_b', name: '新猫娘' }],
  }) });
  assert.equal(element('#theater-cast-toggle').checked, true, '上一个角色世代的读取不得改写开关');
  assert.equal(element('#theater-cast-select').value, 'cast_b', '上一个角色世代的读取不得清空登台角色');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_READ_SCENARIO = r"""async function run() {
  // 切换角色后发出的读取必须落在新世代上：先递增角色世代、再读选项，否则这次读取会被自己的
  // 过期检查丢掉，下拉框一直停在切换前的状态。
  function castReadIndexes() {
    return requests.map((request, index) => (/\/cast\/options$/.test(request.url) ? index : -1))
      .filter(index => index >= 0);
  }
  function settleAt(index, response) {
    const [request] = requests.splice(index, 1);
    request.resolve(response);
    return tick().then(() => tick()).then(() => tick());
  }
  docListeners.DOMContentLoaded();
  await tick(); await tick();
  window.dispatchEvent({ type: 'message', origin: 'https://local.test', data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  assert.equal(castReadIndexes().length, 2, '切换后应发出新的读取');
  await settleAt(castReadIndexes()[1], { status: 200, ok: true, json: async () => ({
    ok: true, enabled: true, character_id: '', characters: [{ character_id: 'cast_b', name: '新猫娘' }],
  }) });
  assert.equal(element('#theater-cast-toggle').checked, true, '切换后发出的读取必须生效');
  assert.equal(element('#theater-cast-select').value, '', '空选择应落到“跟随当前角色”');
  assert.match(element('#theater-cast-select').textContent, /新猫娘/);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_RECOVERY_READ_BINDING_SCENARIO = "async function run() {\n" + _RESPOND_SAVE + r"""
  // 服务端已记住 cast_b，但首次开关读取被延迟；用户在读取返回前自己打开开关，保存失败。
  docListeners.DOMContentLoaded();
  const toggle = element('#theater-cast-toggle');
  const select = element('#theater-cast-select');
  for (let i = 0; i < 3; i += 1) await tick();
  assert.equal(requests.some(r => /\/cast\/options$/.test(r.url)), true, '首次读取应在途');
  toggle.checked = true;
  toggle.listeners.change.call(toggle);
  await respondSave(500, { ok: false, reason: 'numeric_cast_options_save_failed' });
  // 回退到当前角色：绑定没变，这一次不重载剧本。
  assert.ok(!requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)), '回退后不应按 cast_b 重载');
  // 保存期间被作废的首次读取先返回，内容不该再被采用。
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  assert.ok(!requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)), '作废的读取不得触发重载');
  // 补读带回服务端记住的 cast_b：绑定变了，必须在恢复控件前按 cast_b 重新读取剧本。
  await respond(/\/cast\/options$/, { ok: true, enabled: true, character_id: 'cast_b', characters: [
    { character_id: 'cast_b', name: '新猫娘' },
  ] });
  assert.equal(select.value, 'cast_b', '补读带回的登台角色应当落到下拉框');
  assert.ok(requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)),
    '补读改变了绑定后必须按 cast_b 重读剧本，否则下拉显示 cast_b 而请求仍发当前角色');
  assert.equal(toggle.disabled, true, '补读触发的重载期间控件保持停用');
  // 重载完成后开演：开场请求必须带补读回来的 cast_b，不能仍是当前角色 A。
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  element('#theater-start-btn').listeners.click();
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await tick(); await tick();
  const start = requests.find(request => request.url.includes('/session/start'));
  assert.ok(start, '应当发出开场请求');
  assert.equal(JSON.parse(start.options.body).character_id, 'cast_b',
    '下拉显示 cast_b 时，开场请求必须带 cast_b');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ARCHIVE_WRITTEN_WITHOUT_PENDING_SCENARIO = r"""async function run() {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const [archive] = requests.splice(requests.findIndex(r => /\/session\/archive$/.test(r.url)), 1);
  archive.resolve({ status: 502, ok: false, json: async () => ({
    ok: false,
    reason: 'numeric_archive_memory_failed',
    archive_status: 'written',
    archive_public_pending: false,
  }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  assert.equal(element('#theater-modal').hidden, true, 'written 回执不得再提供保存/跳过');
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '不得发送跳过请求');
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


_CAST_ARCHIVE_OUTCOME_RESTORES_PROMPT_SCENARIO = r"""async function run() {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const [firstArchive] = requests.splice(requests.findIndex(r => /\/session\/archive$/.test(r.url)), 1);
  const firstPayload = JSON.parse(firstArchive.options.body);
  firstArchive.resolve({ status: 502, ok: false, json: async () => ({ ok: false, reason: 'numeric_archive_memory_failed' }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?/.test(r.url)); i += 1) await tick();
  const checkIndex = requests.findIndex(r => /\/session\/active\?/.test(r.url));
  assert.ok(checkIndex >= 0, '保存响应缺少状态时必须回读当前会话');
  const [check] = requests.splice(checkIndex, 1);
  check.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  }) });
  for (let i = 0; i < 12 && element('#theater-modal-error').hidden; i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '确认仍为 pending 后应恢复询问');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  assert.equal(element('#theater-modal-cancel').hidden, false, '确认未写入后应重新提供暂不记录');
  assert.match(element('#theater-modal-cancel').textContent, /暂不记录/);
  assert.equal(element('#theater-modal-error').hidden, false, '恢复询问时应显示保存失败提示');
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const retryIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(retryIndex >= 0, '恢复询问后再次确认应重新发送归档');
  const [retry] = requests.splice(retryIndex, 1);
  assert.deepEqual(JSON.parse(retry.options.body), firstPayload, '重试必须复用同一归档请求 ID');
  retry.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'written' }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '不得发送跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ARCHIVE_OUTCOME_RETRY_CHECK_SCENARIO = r"""async function run() {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const [firstArchive] = requests.splice(requests.findIndex(r => /\/session\/archive$/.test(r.url)), 1);
  const firstPayload = JSON.parse(firstArchive.options.body);
  firstArchive.resolve(Promise.reject(new Error('network dropped')));
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?/.test(r.url)); i += 1) await tick();
  let checkIndex = requests.findIndex(r => /\/session\/active\?/.test(r.url));
  assert.ok(checkIndex >= 0, '保存结果不明时应回读当前会话');
  const [firstCheck] = requests.splice(checkIndex, 1);
  // 核对请求暂时失败：不得先恢复跳过选项，只能提供重试核对。
  firstCheck.resolve({ status: 200, ok: true, json: async () => ({ ok: false }) });
  for (let i = 0; i < 12 && !/重试核对/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.match(element('#theater-modal-confirm').textContent, /重试核对/);
  assert.equal(element('#theater-modal-cancel').hidden, false, '核对结果不明时仍可稍后核对并退出');
  assert.match(element('#theater-modal-cancel').textContent, /稍后核对/);
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '核对失败时不得发送跳过请求');
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?/.test(r.url)); i += 1) await tick();
  checkIndex = requests.findIndex(r => /\/session\/active\?/.test(r.url));
  assert.ok(checkIndex >= 0, '点击重试核对后应再次回读当前会话');
  const [secondCheck] = requests.splice(checkIndex, 1);
  secondCheck.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'written',
    archive_request_id: 'archive_a',
    archive_public_pending: true,
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const retryIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(retryIndex >= 0, '核对确认 written 后应转入冷档补发');
  const [retry] = requests.splice(retryIndex, 1);
  assert.deepEqual(JSON.parse(retry.options.body), firstPayload, '补发必须复用同一回执与归档请求 ID');
  retry.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  assert.equal(element('#theater-modal').hidden, true, '补发完成后弹窗收起');
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '不得发送跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ARCHIVE_OUTCOME_WRITING_LATER_SCENARIO = r"""async function run() {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 5,
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const [firstArchive] = requests.splice(requests.findIndex(r => /\/session\/archive$/.test(r.url)), 1);
  assert.equal(JSON.parse(firstArchive.options.body).revision, 5, '待处理回执必须使用服务端回执修订号');
  firstArchive.resolve(Promise.reject(new Error('network dropped')));
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?/.test(r.url)); i += 1) await tick();
  let checkIndex = requests.findIndex(r => /\/session\/active\?/.test(r.url));
  const [firstCheck] = requests.splice(checkIndex, 1);
  firstCheck.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 5,
    archive_status: 'writing',
    archive_request_id: 'archive_a',
  }) });
  for (let i = 0; i < 12 && !/重试核对/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.match(element('#theater-modal-confirm').textContent, /重试核对/);
  assert.match(element('#theater-modal-cancel').textContent, /稍后核对/);
  assert.equal(element('#theater-modal-cancel').hidden, false, 'writing 期间应允许稍后核对退出');
  assert.equal(element('#theater-cast-toggle').disabled, true, '待核对回执处理期间选角控件保持锁定');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), 'writing 期间不得提供跳过');

  element('#theater-modal-cancel').listeners.click();
  await tick(); await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true, '稍后核对应关闭弹窗');
  assert.equal(element('#theater-cast-toggle').disabled, false, '稍后核对退出后应恢复选角控件');
  assert.ok(!requests.some(r => /\/session\/archive$/.test(r.url)), '稍后核对不得自行重发归档');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '稍后核对不得发送跳过请求');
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
    end_receipt_revision: 5,
    archive_status: 'writing',
    archive_request_id: 'archive_a',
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
    end_receipt_revision: 5,
    archive_status: 'writing',
    archive_request_id: 'archive_a',
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  index = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(index >= 0, '核对仍为 writing 且回执属于当前会话时，应使用原 request_id 重新提交保存');
  const [recovery] = requests.splice(index, 1);
  const recoveryPayload = JSON.parse(recovery.options.body);
  assert.equal(recoveryPayload.end_receipt_id, 'receipt_a');
  assert.equal(recoveryPayload.archive_request_id, 'archive_a', '恢复保存必须复用原 archive_request_id');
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


_CAST_ARCHIVE_SKIP_ALREADY_WRITTEN_SCENARIO = r"""async function run() {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 5,
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  element('#theater-modal-cancel').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive\/skip$/.test(r.url)); i += 1) await tick();
  const [skip] = requests.splice(requests.findIndex(r => /\/session\/archive\/skip$/.test(r.url)), 1);
  const skipPayload = JSON.parse(skip.options.body);
  assert.equal(skipPayload.revision, 5);
  skip.resolve({ status: 409, ok: false, json: async () => ({
    ok: false, reason: 'numeric_archive_already_written',
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?/.test(r.url)); i += 1) await tick();
  const checkIndex = requests.findIndex(r => /\/session\/active\?/.test(r.url));
  assert.ok(checkIndex >= 0, '跳过返回已写入后应回读当前会话');
  const [check] = requests.splice(checkIndex, 1);
  check.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_request_id: 'archive_a',
    archive_public_pending: true,
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const publishIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(publishIndex >= 0, '核对为 written-pending 后应自动补发冷档');
  const [publish] = requests.splice(publishIndex, 1);
  const publishPayload = JSON.parse(publish.options.body);
  assert.deepEqual(publishPayload, {
    story_id: 'story_a', session_id: 'session_a', revision: 5,
    end_receipt_id: 'receipt_a', archive_request_id: 'archive_a',
  });
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?/.test(r.url)); i += 1) await tick();
  const lateCheckIndex = requests.findIndex(r => /\/session\/active\?/.test(r.url));
  assert.ok(lateCheckIndex >= 0, '补发完成后会话修订号较新时应回读是否出现更新回执');
  const [lateCheck] = requests.splice(lateCheckIndex, 1);
  lateCheck.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_request_id: 'archive_a',
  }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true, '核对结束后旧询问应收起');
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
  assert.equal(element('#theater-cast-toggle').disabled, false, '结束旧询问后应恢复选角控件');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '不得再次发送跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_PUBLIC_PUBLISH_KEEPS_OTHER_MODAL_SCENARIO = r"""async function run() {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    archive_status: 'written',
    archive_request_id: 'archive_a',
    archive_public_pending: true,
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/archive$/.test(r.url)); i += 1) await tick();
  const publishIndex = requests.findIndex(r => /\/session\/archive$/.test(r.url));
  assert.ok(publishIndex >= 0, '刷新后应自动补发冷档');
  // 补发请求在途时玩家打开忘记剧本确认框；补发完成不得误关这个确认框。
  element('#theater-forget-memory-btn').listeners.click();
  await tick(); await tick();
  assert.match(element('#theater-modal-title').textContent, /忘记该剧本/);
  assert.equal(element('#theater-modal').hidden, false);
  const [publish] = requests.splice(publishIndex, 1);
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  assert.equal(element('#theater-modal').hidden, false, '冷档补发不得关闭其他确认框');
  assert.match(element('#theater-modal-title').textContent, /忘记该剧本/, '其他确认框内容必须保持不变');
  element('#theater-modal-cancel').listeners.click();
  await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true, '取消后确认框正常收起');
  assert.ok(!requests.some(r => /\/memory\/forget$/.test(r.url)), '取消遗忘不得发送删除请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CROSS_WINDOW_CANDIDATE_MISMATCH_SCENARIO = r"""async function run() {
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
""" + _CAST_LOADING + r"""
  assert.equal(toggle.disabled, false);
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: {
    schema: 'neko.theater.interpage.v1',
    action: 'theater:post-end',
    story_id: 'story_a',
    session_id: 'session_b',
    end_receipt_id: 'receipt_b',
  } });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a/.test(r.url)); i += 1) await tick();
  const activeIndex = requests.findIndex(r => /\/session\/active\?story_id=story_a/.test(r.url));
  assert.ok(activeIndex >= 0, '收到跨窗口结束通知后应读取当前绑定的活动会话');
  assert.equal(toggle.disabled, false, '候选回执未经活动会话确认前不得锁住选角开关');
  assert.equal(select.disabled, false, '候选回执未经活动会话确认前不得锁住登台角色下拉');
  const [activeRequest] = requests.splice(activeIndex, 1);
  activeRequest.resolve({ status: 404, ok: false, json: async () => ({ ok: false }) });
  await tick(); await tick(); await tick();
  assert.equal(toggle.disabled, false, '不匹配的候选回执清除后选角开关保持可用');
  assert.equal(select.disabled, false, '不匹配的候选回执清除后登台角色下拉保持可用');
  assert.equal(element('#theater-modal').hidden, true, '清除候选不得弹出记忆询问');
  assert.ok(!requests.some(r => /\/session\/archive($|\/skip$)/.test(r.url)), '清除本地候选不得写入或跳过服务器回执');
  assert.ok(requests.every(r => !r.options || r.options.method !== 'POST'), '清除候选只能读取活动会话，不得发送写请求');
  // 候选若未真正清除，点击“更多剧本”会被残留回执挡住；导航到市场证明本地候选已经丢弃。
  let navigatedTo = null;
  window.location.assign = url => { navigatedTo = url; };
  element('#theater-market-btn').listeners.click();
  await tick();
  assert.equal(navigatedTo, '/theater?market=browse', '404 清除候选后“更多剧本”必须正常导航');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CROSS_WINDOW_CANDIDATE_CONFIRMED_SCENARIO = r"""async function run() {
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
""" + _CAST_LOADING + r"""
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: {
    schema: 'neko.theater.interpage.v1',
    action: 'theater:post-end',
    story_id: 'story_a',
    session_id: 'session_b',
    end_receipt_id: 'receipt_b',
  } });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a/.test(r.url)); i += 1) await tick();
  const activeIndex = requests.findIndex(r => /\/session\/active\?story_id=story_a/.test(r.url));
  assert.ok(activeIndex >= 0);
  assert.equal(toggle.disabled, false, '确认候选前选角应保持可用');
  assert.equal(select.disabled, false, '确认候选前登台角色下拉应保持可用');
  const [activeRequest] = requests.splice(activeIndex, 1);
  activeRequest.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_b', status: 'ended', revision: 4 },
    end_receipt_id: 'receipt_b',
    end_receipt_revision: 4,
    archive_status: 'pending',
    archive_request_id: 'archive_b',
  }) });
  await tick(); await tick(); await tick();
  assert.equal(toggle.disabled, true, '活动会话确认候选属于当前绑定后才锁住选角');
  assert.equal(select.disabled, true, '活动会话确认候选属于当前绑定后才锁住下拉');
  await respond(/\/memory\/archives\?/, { ok: true, archives: [] });
  for (let i = 0; i < 12 && !/记下本次演绎/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false);
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  assert.match(element('#theater-modal-cancel').textContent, /暂不记录/);
  assert.ok(!requests.some(r => /\/session\/archive($|\/skip$)/.test(r.url)), '确认候选只读取活动会话，不得提前写入或跳过');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_UNCERTAIN_SAVE_REREADS_SCENARIO = r"""async function run() {
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
""" + _CAST_LOADING + r"""
  select.value = 'cast_c';
  assert.equal(select.value, 'cast_c', '保存前夹具必须真实选中 cast_c 选项');
  select.listeners.change.call(select);
  const isSave = request => request.url.endsWith('/cast/options') && request.options.method === 'POST';
  const isRead = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
  for (let i = 0; i < 12 && !requests.some(isSave); i += 1) await tick();
  let saveIndex = requests.findIndex(isSave);
  assert.ok(saveIndex >= 0, '应当发出选角保存请求');
  const [save] = requests.splice(saveIndex, 1);
  assert.deepEqual(JSON.parse(save.options.body), { enabled: true, character_id: 'cast_c' });
  save.resolve(Promise.reject(new Error('network dropped')));
  for (let i = 0; i < 12 && !requests.some(isRead); i += 1) await tick();
  let readIndex = requests.findIndex(isRead);
  assert.ok(readIndex >= 0, '保存结果不明时应补读一次服务端设置');
  assert.equal(toggle.disabled, true, '补读确认期间选角开关保持停用');
  assert.equal(select.disabled, true, '补读确认期间登台角色下拉保持停用');
  assert.ok(!requests.some(r => /\/stories\?character_id=cast_c/.test(r.url)), '确认服务端设置前不得按乐观角色请求剧本');
  const [readRequest] = requests.splice(readIndex, 1);
  // 这只读可能早于仍在等锁的 POST 完成：读到旧值不能当作失败结论，必须继续核对。
  readRequest.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    enabled: false,
    character_id: '',
    characters: [
      { character_id: 'cast_b', name: '新猫娘' },
      { character_id: 'cast_c', name: '三号猫娘' },
    ],
  }) });
  for (let i = 0; i < 12 && !/重试核对/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '读到与提交值不一致的旧设置时应保留核对入口');
  assert.equal(element('#theater-modal-confirm').disabled, false, '核对弹窗应允许再次核对');
  assert.equal(toggle.disabled, true, '核对确认前选角开关保持停用');
  assert.equal(select.disabled, true, '核对确认前登台角色下拉保持停用');
  assert.ok(!requests.some(r => /\/stories(\?|$)/.test(r.url)), '核对确认前不得按旧值重载剧本');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /保存失败/, '旧读取不得直接判成保存失败');
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(isRead); i += 1) await tick();
  readIndex = requests.findIndex(isRead);
  assert.ok(readIndex >= 0, '点击重试核对后应再次读取服务端设置');
  const [retryRead] = requests.splice(readIndex, 1);
  retryRead.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    enabled: true,
    character_id: 'cast_c',
    characters: [
      { character_id: 'cast_b', name: '新猫娘' },
      { character_id: 'cast_c', name: '三号猫娘' },
    ],
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)); i += 1) await tick();
  assert.ok(requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)), '核对一致后应按确认的绑定重载剧本');
  assert.equal(element('#theater-modal').hidden, true, '核对成功后核对弹窗收起');
  assert.equal(toggle.disabled, true, '按确认角色重载期间选角开关保持停用');
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_c$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  for (let i = 0; i < 8; i += 1) await tick();
  assert.equal(toggle.checked, true, '界面必须采用服务端确认的开启状态');
  assert.equal(select.value, 'cast_c', '下拉应采用确认的登台角色');
  assert.equal(toggle.disabled, false, '确认并重载结束后选角控件恢复可用');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /保存失败/);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_CROSS_WINDOW_CANDIDATE_OTHER_RECEIPT_SCENARIO = r"""async function run() {
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
""" + _CAST_LOADING + r"""
  // 页面绑定 cast_b 时收到另一窗口对同剧本的结束通知：/session/active 返回当前绑定自己的待处理回执。
  // 候选属于其他回执，应丢弃；但当前绑定确认的待处理回执必须独立提示，不能一起被清掉。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: {
    schema: 'neko.theater.interpage.v1',
    action: 'theater:post-end',
    story_id: 'story_a',
    session_id: 'session_b',
    end_receipt_id: 'receipt_c',
  } });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a/.test(r.url)); i += 1) await tick();
  const activeIndex = requests.findIndex(r => /\/session\/active\?story_id=story_a/.test(r.url));
  assert.ok(activeIndex >= 0, '收到跨窗口结束通知后应读取当前绑定的活动会话');
  const [activeRequest] = requests.splice(activeIndex, 1);
  activeRequest.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_b', status: 'ended', revision: 4 },
    end_receipt_id: 'receipt_b',
    end_receipt_revision: 4,
    archive_status: 'pending',
    archive_request_id: 'archive_b',
  }) });
  await tick(); await tick(); await tick();
  assert.equal(toggle.disabled, true, '当前绑定自己的待处理回执确认后应锁住选角');
  await respond(/\/memory\/archives\?/, { ok: true, archives: [] });
  for (let i = 0; i < 12 && !/记下本次演绎/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '当前绑定自己的待处理回执应继续询问');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  assert.match(element('#theater-modal-cancel').textContent, /暂不记录/);
  assert.ok(!requests.some(r => /\/session\/archive($|\/skip$)/.test(r.url)), '确认回执前不得写入或跳过');
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  const saveIndex = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(saveIndex >= 0, '确认后应保存当前绑定的待处理回执');
  const [save] = requests.splice(saveIndex, 1);
  const body = JSON.parse(save.options.body);
  assert.equal(body.session_id, 'session_b');
  assert.equal(body.end_receipt_id, 'receipt_b', '不得把其他回执的候选 ID 当成自己的回执');
  assert.equal(body.archive_request_id, 'archive_b', '应采用 /session/active 确认回执自己的请求 ID');
  assert.equal(body.revision, 4);
  save.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'written', archive_status: 'written' }) });
  await respond(/\/memory\/archives\?/, { ok: true, archives: [] });
  for (let i = 0; i < 12 && toggle.disabled; i += 1) await tick();
  assert.equal(toggle.disabled, false, '处理完回执后选角恢复可用');
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_UNCERTAIN_SAVE_VERIFY_RETRY_SCENARIO = r"""async function run() {
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
""" + _CAST_LOADING + r"""
  select.value = 'cast_c';
  select.listeners.change.call(select);
  const isSave = request => request.url.endsWith('/cast/options') && request.options.method === 'POST';
  const isRead = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
  for (let i = 0; i < 12 && !requests.some(isSave); i += 1) await tick();
  let index = requests.findIndex(isSave);
  assert.ok(index >= 0);
  const [save] = requests.splice(index, 1);
  save.resolve(Promise.reject(new Error('network dropped')));
  for (let i = 0; i < 12 && !requests.some(isRead); i += 1) await tick();
  index = requests.findIndex(isRead);
  assert.ok(index >= 0, '保存结果不明时应补读一次服务端设置');
  const [firstRead] = requests.splice(index, 1);
  firstRead.resolve({ status: 503, ok: false, json: async () => ({ ok: false }) });
  for (let i = 0; i < 12 && !/重试核对/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '补读失败应弹出结果未确认的核对入口');
  assert.match(element('#theater-modal-title').textContent, /无法确认登台角色设置/);
  assert.match(element('#theater-modal-body').textContent, /暂时无法确认登台角色设置是否已保存/);
  assert.equal(element('#theater-modal-confirm').textContent, '重试核对');
  assert.equal(element('#theater-modal-cancel').hidden, false, '核对弹窗应提供显式退出并重新读取入口');
  assert.equal(element('#theater-modal-cancel').textContent, '退出核对并重新读取');
  assert.equal(toggle.disabled, true, '结果未确认期间选角开关保持停用');
  assert.equal(select.disabled, true, '结果未确认期间登台角色下拉保持停用');
  assert.equal(select.value, 'cast_c', '结果未确认时不得先恢复旧的角色显示');
  assert.ok(!requests.some(r => /\/stories\?character_id=cast_c/.test(r.url)), '核对成功前不得按乐观绑定读取故事');
  // 核对期间的持久弹窗不允许用 Escape 收起：否则 busy 会被解除，但设置仍未确认。
  let escapePrevented = 0;
  docListeners.keydown({ key: 'Escape', preventDefault() { escapePrevented += 1; } });
  await tick(); await tick();
  assert.equal(escapePrevented, 1, '核对弹窗应拦截 Escape 的默认关闭行为');
  assert.equal(element('#theater-modal').hidden, false, 'Escape 不得收起核对弹窗');
  assert.equal(element('#theater-modal-confirm').disabled, false, 'Escape 后核对按钮仍可点击');
  assert.equal(toggle.disabled, true, 'Escape 后选角控件仍保持停用');
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(isRead); i += 1) await tick();
  index = requests.findIndex(isRead);
  assert.ok(index >= 0, '点击重试核对后应再次读取服务端设置');
  assert.equal(toggle.disabled, true, '重试核对期间选角控件保持停用');
  assert.equal(element('#theater-modal-confirm').disabled, true, '核对请求在途时按钮停用');
  const [retryRead] = requests.splice(index, 1);
  // 重试读取又赶上旧值：仍不能判成失败或恢复操作，继续留在核对状态。
  retryRead.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    enabled: false,
    character_id: 'cast_b',
    characters: [
      { character_id: 'cast_b', name: '新猫娘' },
      { character_id: 'cast_c', name: '三号猫娘' },
    ],
  }) });
  for (let i = 0; i < 12 && element('#theater-modal-confirm').disabled; i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '重试仍读到旧值时核对弹窗保持显示');
  assert.equal(element('#theater-modal-confirm').disabled, false, '重试仍读到旧值时应允许继续核对');
  assert.equal(toggle.disabled, true, '重试仍读到旧值时选角控件保持停用');
  assert.ok(!requests.some(r => /\/stories(\?|$)/.test(r.url)), '重试仍读到旧值时不得按旧绑定重载故事');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /保存失败/, '重试仍读到旧值不得显示保存失败');
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(isRead); i += 1) await tick();
  index = requests.findIndex(isRead);
  assert.ok(index >= 0, '再次重试核对应再次读取服务端设置');
  const [finalRead] = requests.splice(index, 1);
  finalRead.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    enabled: true,
    character_id: 'cast_c',
    characters: [
      { character_id: 'cast_b', name: '新猫娘' },
      { character_id: 'cast_c', name: '三号猫娘' },
    ],
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)); i += 1) await tick();
  assert.ok(requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)), '核对成功后应按确认的绑定重载故事');
  assert.equal(toggle.disabled, true, '重载期间选角控件保持停用');
  assert.equal(element('#theater-modal').hidden, true, '核对成功后核对弹窗收起');
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_c$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  for (let i = 0; i < 12 && toggle.disabled; i += 1) await tick();
  assert.equal(toggle.disabled, false, '核对并重载结束后选角控件恢复可用');
  assert.equal(select.disabled, false);
  assert.equal(select.value, 'cast_c');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /保存失败/);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_UNCERTAIN_SAVE_EXIT_RELOAD_SCENARIO = r"""async function run() {
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
""" + _CAST_LOADING + r"""
  select.value = 'cast_c';
  select.listeners.change.call(select);
  const isSave = request => request.url.endsWith('/cast/options') && request.options.method === 'POST';
  const isRead = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
  for (let i = 0; i < 12 && !requests.some(isSave); i += 1) await tick();
  let index = requests.findIndex(isSave);
  assert.ok(index >= 0);
  const [save] = requests.splice(index, 1);
  save.resolve(Promise.reject(new Error('network dropped')));
  for (let i = 0; i < 12 && !requests.some(isRead); i += 1) await tick();
  index = requests.findIndex(isRead);
  assert.ok(index >= 0);
  const [firstRead] = requests.splice(index, 1);
  firstRead.resolve({ status: 503, ok: false, json: async () => ({ ok: false }) });
  for (let i = 0; i < 12 && !/重试核对/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal-cancel').textContent, '退出核对并重新读取');
  // 玩家选择退出核对：先通过一次服务端读取确认实际绑定，再按该绑定重载列表。
  element('#theater-modal-cancel').listeners.click();
  for (let i = 0; i < 12 && !requests.some(isRead); i += 1) await tick();
  index = requests.findIndex(isRead);
  assert.ok(index >= 0, '退出核对时应先重新读取服务端设置');
  assert.equal(element('#theater-modal-cancel').disabled, true, '退出核对读取在途时按钮停用');
  assert.equal(element('#theater-modal-confirm').disabled, true, '退出核对读取在途时按钮停用');
  assert.equal(toggle.disabled, true, '服务端设置未确认前选角控件保持停用');
  const [exitRead] = requests.splice(index, 1);
  exitRead.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    enabled: true,
    character_id: 'cast_b',
    characters: [
      { character_id: 'cast_b', name: '新猫娘' },
      { character_id: 'cast_c', name: '三号猫娘' },
    ],
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)); i += 1) await tick();
  assert.ok(requests.some(r => /\/stories\?character_id=cast_b$/.test(r.url)), '退出核对后应按服务端确认的 cast_b 重载列表');
  assert.ok(!requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)), '不得按未确认的提交值 cast_c 读取列表');
  assert.equal(element('#theater-modal').hidden, true, '读取成功后应退出核对弹窗');
  assert.equal(toggle.disabled, true, '按确认绑定重载期间选角控件保持停用');
  await respond(/\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_b$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_b$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_b$/, { ok: true, character_id: 'cast_b', stories: [] });
  for (let i = 0; i < 12 && toggle.disabled; i += 1) await tick();
  assert.equal(toggle.disabled, false, '按服务端确认值重载完成后恢复操作');
  assert.equal(select.value, 'cast_b', '页面回落到服务端确认的 cast_b');
  assert.match(element('#theater-inline-feedback').textContent, /登台角色设置未确认，已重新读取服务端设置/, '应提示已按服务端设置重置');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_DURING_VERIFY_RELOADS_AFTER_CONFIRM_SCENARIO = r"""async function run() {
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
""" + _CAST_LOADING + r"""
  // 保存结果不明、核对弹窗显示期间切了猫娘：不得立刻按乐观角色重载列表或读取选项，
  // 必须在新的角色世代里先自动核对出与提交值一致的绑定，再按确认绑定重载故事并解锁。
  select.value = 'cast_c';
  select.listeners.change.call(select);
  const isSave = request => request.url.endsWith('/cast/options') && request.options.method === 'POST';
  const isRead = request => /\/cast\/options$/.test(request.url) && request.options.method !== 'POST';
  for (let i = 0; i < 12 && !requests.some(isSave); i += 1) await tick();
  let index = requests.findIndex(isSave);
  assert.ok(index >= 0);
  const [save] = requests.splice(index, 1);
  save.resolve(Promise.reject(new Error('network dropped')));
  for (let i = 0; i < 12 && !requests.some(isRead); i += 1) await tick();
  index = requests.findIndex(isRead);
  assert.ok(index >= 0, '保存结果不明时应补读服务端设置');
  const [firstRead] = requests.splice(index, 1);
  firstRead.resolve({ status: 503, ok: false, json: async () => ({ ok: false }) });
  for (let i = 0; i < 12 && !/重试核对/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '补读失败应弹出核对入口');
  assert.equal(toggle.disabled, true);
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await tick(); await tick();
  assert.ok(!requests.some(r => /\/stories(\?|$)/.test(r.url)), '待核实期间切角色不得立刻重载仍不确定的列表');
  for (let i = 0; i < 12 && !requests.some(isRead); i += 1) await tick();
  index = requests.findIndex(isRead);
  assert.ok(index >= 0, '切换角色后应在新世代自动核对一次选项');
  assert.equal(element('#theater-modal').hidden, true, '新世代核对进行中不残留旧核对弹窗');
  assert.equal(toggle.disabled, true, '新世代核对确认前选角控件保持停用');
  assert.ok(!requests.some(r => /\/stories(\?|$)/.test(r.url)), '新世代自动核对返回前不得按任何角色重载列表');
  const [confirmRead] = requests.splice(index, 1);
  confirmRead.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    enabled: true,
    character_id: 'cast_c',
    characters: [
      { character_id: 'cast_b', name: '新猫娘' },
      { character_id: 'cast_c', name: '三号猫娘' },
    ],
  }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)); i += 1) await tick();
  assert.ok(requests.some(r => /\/stories\?character_id=cast_c$/.test(r.url)), '核对出与提交值一致的绑定后应按确认角色重载故事');
  assert.equal(select.value, 'cast_c');
  assert.equal(toggle.disabled, true, '重载期间选角控件保持停用');
  await respond(/\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a&character_id=cast_c$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a&character_id=cast_c$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories\?character_id=cast_c$/, { ok: true, character_id: 'cast_c', stories: [] });
  for (let i = 0; i < 12 && toggle.disabled; i += 1) await tick();
  assert.equal(toggle.disabled, false, '确认并重载结束后控件恢复可用');
  assert.equal(select.disabled, false);
  assert.equal(element('#theater-modal').hidden, true, '确认完成后核对弹窗保持收起');
  assert.equal(element('#theater-modal-confirm').disabled, false, '核对完成后隐藏弹窗按钮不应残留停用');
  assert.equal(element('#theater-modal-cancel').disabled, false, '核对完成后隐藏取消按钮不应残留停用');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_PUBLISH_OLDER_RECEIPT_RECHECK_AFTER_FAILURE_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 12; attempt += 1) {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_request_id: 'archive_old',
    archive_public_pending: true,
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  let index = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(index >= 0, '刷新后应自动补发旧回执冷档');
  const [publish] = requests.splice(index, 1);
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  index = requests.findIndex(r => /\/session\/active\?story_id=story_a$/.test(r.url));
  assert.ok(index >= 0, '补发较早回执后应重新读取活动会话核对更新回执');
  const [failedCheck] = requests.splice(index, 1);
  failedCheck.resolve({ status: 503, ok: false, json: async () => ({ ok: false }) });
  for (let i = 0; i < 12 && !/重新核对较新演绎/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '较新演绎核对失败时必须保留重新核对入口');
  assert.match(element('#theater-modal-title').textContent, /较早的演绎已记下/);
  assert.match(element('#theater-modal-body').textContent, /暂时无法核对较新演绎是否已记录/);
  assert.match(element('#theater-modal-confirm').textContent, /重新核对较新演绎/);
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下/, '较新演绎未核实时不得宣称全部记下');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '不得发送跳过请求');
  assert.ok(!requests.some(r => /\/memory\/archives\?/.test(r.url)), '较新演绎未核对前不得按旧回执收尾刷新档案列表');
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  index = requests.findIndex(r => /\/session\/active\?story_id=story_a$/.test(r.url));
  assert.ok(index >= 0, '点击重新核对应再次读取活动会话');
  const [retryCheck] = requests.splice(index, 1);
  retryCheck.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_new',
    end_receipt_revision: 6,
    archive_status: 'pending',
    archive_request_id: 'archive_new',
  }) });
  for (let i = 0; i < 12 && !/记下本次演绎/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '重新核对成功后应继续询问较新演绎');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  assert.equal(element('#theater-cast-toggle').disabled, true, '新回执等待决定期间选角控件保持锁定');
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  index = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(index >= 0, '确认后应保存较新回执');
  const [save] = requests.splice(index, 1);
  const saveBody = JSON.parse(save.options.body);
  assert.equal(saveBody.end_receipt_id, 'receipt_new');
  assert.equal(saveBody.archive_request_id, 'archive_new');
  assert.equal(saveBody.revision, 6);
  save.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'written', archive_status: 'written' }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true);
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_SWITCH_STORY_RELEASES_PUBLISHED_RECEIPT_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 12; attempt += 1) {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
    { story_id: 'story_b', title: 'Story B', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_request_id: 'archive_old',
    archive_public_pending: true,
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  const publishIndex = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(publishIndex >= 0, '刷新后应自动补发旧回执冷档');
  const [publish] = requests.splice(publishIndex, 1);
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  let checkIndex = requests.findIndex(r => /\/session\/active\?story_id=story_a$/.test(r.url));
  assert.ok(checkIndex >= 0, '补发成功且服务端会话 revision 较新时应回读活动会话');
  const [staleCheck] = requests.splice(checkIndex, 1);
  assert.equal(element('#theater-cast-toggle').disabled, true, '旧回执待核对期间选角控件保持锁定');
  const storyB = element('#theater-story-list').children.find(node => node.dataset.storyId === 'story_b');
  assert.ok(storyB && storyB.listeners.click, '夹具应渲染可点击的 story_b 卡片');
  storyB.listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_b$/.test(r.url)); i += 1) await tick();
  checkIndex = requests.findIndex(r => /\/session\/active\?story_id=story_b$/.test(r.url));
  assert.ok(checkIndex >= 0, '切换剧本应读取新剧本的活动会话');
  const [storyBLoad] = requests.splice(checkIndex, 1);
  storyBLoad.resolve({ status: 404, ok: false, json: async () => ({ ok: false }) });
  await drain(/\/memory\/archives\?story_id=story_b$/, { ok: true, archives: [] });
  await tick(); await tick();
  // 新剧本的 404 不清除原剧本的正式回执；旧核对返回前控件仍可能被旧回执锁着。
  assert.equal(element('#theater-cast-toggle').disabled, true, '过期核对返回前旧回执仍锁定控件（场景前提）');
  staleCheck.resolve({ status: 503, ok: false, json: async () => ({ ok: false }) });
  for (let i = 0; i < 12 && element('#theater-cast-toggle').disabled; i += 1) await tick();
  assert.equal(element('#theater-cast-toggle').disabled, false, '过期核对返回后应清除旧回执并释放选角控件');
  assert.equal(element('#theater-cast-select').disabled, false, '过期核对返回后登台角色下拉也应恢复可用');
  assert.equal(element('#theater-modal').hidden, true, '过期核对不得在新剧本打开核对弹窗');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /已记下|本次演绎/, '不得在新剧本显示旧档的成功提示');
  assert.ok(!requests.some(r => /\/session\/archive($|\/skip$)/.test(r.url)), '过期核对不得在新剧本触发写入或跳过请求');
  assert.ok(!requests.some(r => /\/memory\/archives\?story_id=story_a$/.test(r.url)), '过期核对不得再为旧剧本刷新档案');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_PUBLISH_OLDER_RECEIPT_CHECK_LATER_REFRESHES_ARCHIVES_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 12; attempt += 1) {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_request_id: 'archive_old',
    archive_public_pending: true,
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  const publishIndex = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(publishIndex >= 0, '刷新后应自动补发旧回执冷档');
  const [publish] = requests.splice(publishIndex, 1);
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  let index = requests.findIndex(r => /\/session\/active\?story_id=story_a$/.test(r.url));
  assert.ok(index >= 0, '补发较早回执后应重新读取活动会话核对更新回执');
  const [failedCheck] = requests.splice(index, 1);
  failedCheck.resolve({ status: 503, ok: false, json: async () => ({ ok: false }) });
  for (let i = 0; i < 12 && !/重新核对较新演绎/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '较新演绎核对失败时保留核对入口');
  assert.match(element('#theater-modal-cancel').textContent, /稍后核对/);
  element('#theater-modal-cancel').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/memory\/archives\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  index = requests.findIndex(r => /\/memory\/archives\?story_id=story_a$/.test(r.url));
  assert.ok(index >= 0, '选择稍后核对时也应刷新已发布的档案列表');
  const [archivesRefresh] = requests.splice(index, 1);
  archivesRefresh.resolve({ status: 200, ok: true, json: async () => ({ ok: true, archives: [
    { session_id: 'session_a', revision: 5, episode_status: 'completed', pinned: false },
  ] }) });
  await tick(); await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true, '稍后核对应收起核对弹窗');
  assert.equal(element('#theater-cast-toggle').disabled, false, '稍后核对后选角控件恢复可用');
  assert.match(element('#theater-inline-feedback').textContent, /较早的演绎已记下/, '应保留较早的演绎已记下提示');
  assert.match(element('#theater-inline-feedback').textContent, /暂时无法核对较新演绎/, '应保留较新演绎尚未核实的提示');
  assert.doesNotMatch(element('#theater-inline-feedback').textContent, /本次演绎已记下/, '刷新档案不得被视为确认较新演绎已保存');
  assert.equal(element('#theater-memory-list').children.length, 1, '刷新结果应渲染到档案列表');
  assert.ok(!requests.some(r => /\/session\/archive($|\/skip$)/.test(r.url)), '稍后核对刷新档案不得触发写入或跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ARCHIVE_WRITING_REOPEN_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  const writingData = {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 5,
    archive_status: 'writing',
    archive_request_id: 'archive_a',
  };
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, writingData);
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 12 && !/重试核对/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, 'writing 回执应直接打开核对弹窗');
  assert.match(element('#theater-modal-confirm').textContent, /重试核对/);
  assert.match(element('#theater-modal-cancel').textContent, /稍后核对/);
  assert.doesNotMatch(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  assert.doesNotMatch(element('#theater-modal-cancel').textContent, /暂不记录/);
  assert.equal(element('#theater-cast-toggle').disabled, true, 'writing 核对期间选角控件保持锁定');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), 'writing 回执不得提供跳过');
  element('#theater-modal-cancel').listeners.click();
  await tick(); await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true, '稍后核对应关闭弹窗');
  assert.equal(element('#theater-cast-toggle').disabled, false, '稍后核对退出后选角控件恢复可用');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '稍后核对不得发送跳过请求');

  // 重新打开同一剧本，服务端仍返回 writing：必须继续核对而不是重新提供“暂不记录”。
  const storyCard = element('#theater-story-list').children[0];
  assert.ok(storyCard && storyCard.listeners.click, '剧本卡片应可重新打开');
  storyCard.listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  const reopenIndex = requests.findIndex(r => /\/session\/active\?story_id=story_a$/.test(r.url));
  assert.ok(reopenIndex >= 0, '重新打开剧本应读取活动会话');
  const [reopen] = requests.splice(reopenIndex, 1);
  reopen.resolve({ status: 200, ok: true, json: async () => writingData });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  for (let i = 0; i < 12 && !/重试核对/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false);
  assert.match(element('#theater-modal-confirm').textContent, /重试核对/, '重新打开 writing 回执应恢复核对流程');
  assert.match(element('#theater-modal-cancel').textContent, /稍后核对/);
  assert.doesNotMatch(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  assert.doesNotMatch(element('#theater-modal-cancel').textContent, /暂不记录/);
  assert.equal(element('#theater-cast-toggle').disabled, true, '重新打开后的核对期间选角控件保持锁定');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '重开 writing 回执仍不得发送跳过请求');

  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  const checkIndex = requests.findIndex(r => /\/session\/active\?story_id=story_a$/.test(r.url));
  assert.ok(checkIndex >= 0, '点击重试核对后应再次回读当前会话');
  const [check] = requests.splice(checkIndex, 1);
  check.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_request_id: 'archive_a',
  }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true, '核对确认已写入后收起弹窗');
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
  assert.equal(element('#theater-cast-toggle').disabled, false);
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)), '核对全程不得发送跳过请求');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_PUBLISH_OLDER_RECEIPT_CONTINUES_PROMPT_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 12; attempt += 1) {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_old',
    end_receipt_revision: 5,
    archive_status: 'written',
    archive_request_id: 'archive_old',
    archive_public_pending: true,
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  const publishIndex = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(publishIndex >= 0, '刷新后应自动补发旧回执冷档');
  const [publish] = requests.splice(publishIndex, 1);
  assert.equal(JSON.parse(publish.options.body).end_receipt_id, 'receipt_old');
  publish.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  const checkIndex = requests.findIndex(r => /\/session\/active\?story_id=story_a$/.test(r.url));
  assert.ok(checkIndex >= 0, '补发较早回执后应重新读取活动会话核对更新回执');
  assert.ok(!requests.some(r => /\/memory\/archives\?/.test(r.url)), '发现更新回执前不得按旧回执直接收尾刷新档案列表');
  const [check] = requests.splice(checkIndex, 1);
  check.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_new',
    end_receipt_revision: 6,
    archive_status: 'pending',
    archive_request_id: 'archive_new',
  }) });
  for (let i = 0; i < 12 && !/记下本次演绎/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '收到更新的待处理回执后应继续询问是否保存新增演绎');
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  assert.equal(element('#theater-cast-toggle').disabled, true, '新回执等待决定期间选角控件保持锁定');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)));
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  const saveIndex = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(saveIndex >= 0, '确认后应保存新回执');
  const [save] = requests.splice(saveIndex, 1);
  const saveBody = JSON.parse(save.options.body);
  assert.equal(saveBody.end_receipt_id, 'receipt_new');
  assert.equal(saveBody.archive_request_id, 'archive_new');
  assert.equal(saveBody.revision, 6);
  save.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'written', archive_status: 'written' }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true);
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_PUBLIC_PUBLISH_STILL_PENDING_SCENARIO = r"""async function run() {
  async function drain(pattern, data) {
    for (let attempt = 0; attempt < 12; attempt += 1) {
      if (requests.some(request => pattern.test(request.url))) {
        await respond(pattern, data);
        continue;
      }
      await tick(); await tick();
    }
  }
  const pendingPublicData = {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 6,
    archive_status: 'written',
    archive_request_id: 'archive_a',
    archive_public_pending: true,
  };
  docListeners.DOMContentLoaded();
  window.HTMLElement = FakeElement;
  element('#theater-modal').querySelector = () => new FakeElement('theater-modal-panel');
  element('#theater-modal').hidden = true;
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, pendingPublicData);
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  const publishIndex = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(publishIndex >= 0, '刷新后应自动补发暂存冷档');
  const [publish] = requests.splice(publishIndex, 1);
  publish.resolve({ status: 200, ok: true, json: async () => ({
    ok: true, status: 'written', archive_status: 'written', archive_public_pending: true,
  }) });
  for (let i = 0; i < 12; i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, true, '补发不持有弹窗');
  assert.equal(element('#theater-cast-toggle').disabled, false, '补发仍待重试时应释放本地回执，不锁住选角');
  assert.equal(element('#theater-inline-feedback').hidden, false);
  assert.match(element('#theater-inline-feedback').textContent, /演绎记录写入失败/, '补发仍待重试时不得显示全部完成');
  assert.ok(!requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'), '补发仍待重试时不得在同一流程内循环补发');
  assert.ok(!requests.some(r => /\/memory\/archives\?/.test(r.url)), '补发未完成时不得按已记下刷新档案列表');
  assert.ok(!requests.some(r => /\/session\/archive\/skip$/.test(r.url)));

  // 重新打开剧本时 /active 仍带回可补发状态，应能再次补发并正常收尾。
  const storyCard = element('#theater-story-list').children[0];
  assert.ok(storyCard && storyCard.listeners.click);
  storyCard.listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  const reopenIndex = requests.findIndex(r => /\/session\/active\?story_id=story_a$/.test(r.url));
  assert.ok(reopenIndex >= 0);
  const [reopen] = requests.splice(reopenIndex, 1);
  reopen.resolve({ status: 200, ok: true, json: async () => pendingPublicData });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  const retryIndex = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(retryIndex >= 0, '重新打开剧本后应再次提供补发');
  const [retry] = requests.splice(retryIndex, 1);
  retry.resolve({ status: 200, ok: true, json: async () => ({ ok: true, status: 'already_written' }) });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await tick(); await tick();
  assert.equal(element('#theater-cast-toggle').disabled, false);
  assert.match(element('#theater-inline-feedback').textContent, /已记下/);
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_ARCHIVE_SAVE_PUBLIC_STILL_PENDING_SCENARIO = r"""async function run() {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 6,
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 12 && !/记下本次演绎/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  const saveIndex = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(saveIndex >= 0);
  const [save] = requests.splice(saveIndex, 1);
  save.resolve({ status: 200, ok: true, json: async () => ({
    ok: true, status: 'written', archive_status: 'written', archive_public_pending: true,
  }) });
  for (let i = 0; i < 12; i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, true, '首次保存只完成摘要但冷档仍待发布时应收起弹窗');
  assert.equal(element('#theater-cast-toggle').disabled, false, '待重试状态不得继续锁住选角控件');
  assert.equal(element('#theater-inline-feedback').hidden, false);
  assert.match(element('#theater-inline-feedback').textContent, /演绎记录写入失败/, '首次保存存在待发布冷档时不得显示已记下');
  assert.ok(!requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'), '首次保存不得立即循环补发');
  assert.ok(!requests.some(r => /\/memory\/archives\?/.test(r.url)), '首次保存未全部完成时不得按已记下刷新档案');
}
run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });
"""


_CAST_OLD_READ_KEEPS_NEW_MODAL_SCENARIO = r"""async function run() {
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
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, {
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 6,
    archive_status: 'pending',
    archive_request_id: 'archive_a',
  });
  await drain(/\/memory\/archives\?/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  for (let i = 0; i < 12 && !/记下本次演绎/.test(element('#theater-modal-confirm').textContent); i += 1) await tick();
  assert.match(element('#theater-modal-confirm').textContent, /记下本次演绎/);
  element('#theater-modal-confirm').listeners.click();
  for (let i = 0; i < 12 && !requests.some(r => r.url.endsWith('/session/archive') && r.options.method === 'POST'); i += 1) await tick();
  const saveIndex = requests.findIndex(r => r.url.endsWith('/session/archive') && r.options.method === 'POST');
  assert.ok(saveIndex >= 0);
  const [save] = requests.splice(saveIndex, 1);
  save.resolve(Promise.reject(new Error('network dropped')));
  for (let i = 0; i < 12 && !requests.some(r => /\/session\/active\?story_id=story_a$/.test(r.url)); i += 1) await tick();
  const oldReadIndex = requests.findIndex(r => /\/session\/active\?story_id=story_a$/.test(r.url));
  assert.ok(oldReadIndex >= 0, '保存结果不明时应发出核对请求');
  const [oldRead] = requests.splice(oldReadIndex, 1);

  // 核对请求在途时玩家切了角色：旧弹窗被重载关闭，新角色加载后打开“忘记该剧本”确认框。
  window.dispatchEvent({ type: 'message', origin: window.location.origin, data: { action: 'catgirl_switched' } });
  await respond(/\/cast\/options$/, { ok: true, enabled: false, character_id: '', characters: [] });
  await respond(/\/stories$/, { ok: true, character_id: 'cat_a', stories: [
    { story_id: 'story_a', title: 'Story A', revision: 2, display_intro: {} },
  ] });
  await respond(/\/session\/active\?story_id=story_a$/, { ok: true, session: null });
  await respond(/\/memory\/archives\?story_id=story_a$/, { ok: true, archives: [] });
  await respond(/\/memory\/stories$/, { ok: true, character_id: 'cat_a', stories: [] });
  await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true, '角色重载应关闭旧弹窗');
  element('#theater-forget-memory-btn').listeners.click();
  for (let i = 0; i < 12 && !/忘记该剧本/.test(element('#theater-modal-title').textContent); i += 1) await tick();
  assert.equal(element('#theater-modal').hidden, false, '忘记剧本确认框应已打开');
  assert.match(element('#theater-modal-title').textContent, /忘记该剧本/);
  const newConfirmDisabled = element('#theater-modal-confirm').disabled;
  oldRead.resolve({ status: 200, ok: true, json: async () => ({
    ok: true,
    session: { session_id: 'session_a', status: 'ended', revision: 6 },
    end_receipt_id: 'receipt_a',
    end_receipt_revision: 6,
    archive_status: 'written',
    archive_request_id: 'archive_a',
  }) });
  await tick(); await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, false, '旧回执核对结果不得关闭新角色的确认框');
  assert.match(element('#theater-modal-title').textContent, /忘记该剧本/, '新确认框内容必须保持不变');
  assert.equal(element('#theater-modal-confirm').disabled, newConfirmDisabled, '旧核对不得改写新确认框按钮状态');
  assert.ok(!requests.some(r => /\/memory\/forget$/.test(r.url)), '旧核对返回不得触发遗忘请求');
  element('#theater-modal-cancel').listeners.click();
  await tick(); await tick();
  assert.equal(element('#theater-modal').hidden, true, '玩家取消后确认框正常收起');
  assert.ok(!requests.some(r => /\/memory\/forget$/.test(r.url)), '取消遗忘不得发送删除请求');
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


def test_selector_ignores_a_cast_options_read_that_predates_the_save():
    _run_node(_OPTIONS_HARNESS + _CAST_STALE_READ_SCENARIO)


def test_selector_reloads_for_the_previous_character_when_the_save_fails():
    _run_node(_OPTIONS_HARNESS + _CAST_FAILED_SAVE_SCENARIO)


def test_selector_reloads_an_empty_list_for_the_remembered_cast_character():
    _run_node(_OPTIONS_HARNESS + _CAST_EMPTY_LIST_SCENARIO)


def test_selector_keeps_binding_dependent_actions_disabled_until_cast_options_are_confirmed():
    _run_node(_OPTIONS_HARNESS + _CAST_BINDING_PENDING_GATES_ACTIONS_SCENARIO)


def test_selector_ignores_a_cast_options_read_that_lands_during_the_save():
    _run_node(_OPTIONS_HARNESS + _CAST_READ_DURING_SAVE_SCENARIO)


def test_selector_rereads_the_cast_options_when_the_character_switched_during_a_save():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_DURING_SAVE_SCENARIO)


def test_selector_rereads_when_the_switched_read_returns_after_the_save():
    _run_node(_OPTIONS_HARNESS + _CAST_LATE_SWITCH_READ_SCENARIO)


def test_selector_rereads_when_a_read_issued_before_the_save_returns_during_it():
    _run_node(_OPTIONS_HARNESS + _CAST_EARLY_READ_SCENARIO)


def test_selector_rereads_when_a_read_issued_before_the_save_returns_after_it():
    _run_node(_OPTIONS_HARNESS + _CAST_READ_AFTER_SAVE_SCENARIO)


def test_selector_keeps_the_cast_controls_locked_while_a_session_runs():
    _run_node(_OPTIONS_HARNESS + _CAST_ACTIVE_SCENARIO)


def test_selector_unlocks_the_cast_controls_after_the_end_receipt_is_handled():
    _run_node(_OPTIONS_HARNESS + _CAST_PENDING_RECEIPT_SCENARIO)


def test_selector_retries_a_written_archive_whose_cold_archive_is_still_pending():
    _run_node(_OPTIONS_HARNESS + _CAST_PUBLIC_PENDING_RECEIPT_SCENARIO)


def test_selector_retries_a_pending_public_archive_when_the_archive_list_fails():
    _run_node(_OPTIONS_HARNESS + _CAST_PUBLIC_PENDING_RECEIPT_LIST_FAILURE_SCENARIO)


def test_selector_switches_to_cold_archive_publish_when_the_save_reports_a_written_receipt():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_WRITTEN_TRANSITION_SCENARIO)


def test_selector_finishes_a_written_receipt_reported_without_a_pending_public_archive():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_WRITTEN_WITHOUT_PENDING_SCENARIO)


def test_selector_verifies_an_ambiguous_save_before_offering_save_or_skip():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_OUTCOME_VERIFY_SCENARIO)


def test_selector_restores_save_and_skip_only_after_verification_confirms_pending():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_OUTCOME_RESTORES_PROMPT_SCENARIO)


def test_selector_only_offers_retry_check_when_save_outcome_verification_fails():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_OUTCOME_RETRY_CHECK_SCENARIO)


def test_selector_lets_the_player_check_writing_archive_later_and_unlocks_casting():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_OUTCOME_WRITING_LATER_SCENARIO)


def test_selector_recovers_an_interrupted_writing_archive_with_the_same_request_id():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_WRITING_RECOVERY_SCENARIO)


def test_selector_rechecks_and_finishes_old_prompt_when_skip_reports_already_written():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_SKIP_ALREADY_WRITTEN_SCENARIO)


def test_selector_cold_archive_publish_does_not_close_another_confirmation_modal():
    _run_node(_OPTIONS_HARNESS + _CAST_PUBLIC_PUBLISH_KEEPS_OTHER_MODAL_SCENARIO)


def test_selector_names_the_cast_character_in_the_forget_confirmation():
    _run_node(_OPTIONS_HARNESS + _CAST_FORGET_CONFIRM_SCENARIO)


def test_selector_applies_only_the_latest_cast_options_read():
    _run_node(_OPTIONS_HARNESS + _CAST_READ_ORDER_SCENARIO)


def test_selector_drops_a_cast_read_from_the_previous_character():
    _run_node(_OPTIONS_HARNESS + _CAST_PREVIOUS_CHARACTER_READ_SCENARIO)


def test_selector_reads_cast_options_after_the_character_switch():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_READ_SCENARIO)


def test_selector_reloads_when_the_recovery_read_restores_another_binding():
    _run_node(_OPTIONS_HARNESS + _CAST_RECOVERY_READ_BINDING_SCENARIO)


def test_selector_does_not_lock_casting_for_an_unconfirmed_cross_window_candidate():
    _run_node(_OPTIONS_HARNESS + _CAST_CROSS_WINDOW_CANDIDATE_MISMATCH_SCENARIO)


def test_selector_locks_casting_after_active_confirms_a_cross_window_candidate():
    _run_node(_OPTIONS_HARNESS + _CAST_CROSS_WINDOW_CANDIDATE_CONFIRMED_SCENARIO)


def test_selector_keeps_the_current_bindings_pending_receipt_when_other_window_candidate_differs():
    _run_node(_OPTIONS_HARNESS + _CAST_CROSS_WINDOW_CANDIDATE_OTHER_RECEIPT_SCENARIO)


def test_selector_rereads_cast_options_when_a_save_response_is_lost():
    _run_node(_OPTIONS_HARNESS + _CAST_UNCERTAIN_SAVE_REREADS_SCENARIO)


def test_selector_keeps_cast_outcome_unconfirmed_until_retry_read_succeeds():
    _run_node(_OPTIONS_HARNESS + _CAST_UNCERTAIN_SAVE_VERIFY_RETRY_SCENARIO)


def test_selector_exits_cast_verification_by_reading_and_reloading_the_server_binding():
    _run_node(_OPTIONS_HARNESS + _CAST_UNCERTAIN_SAVE_EXIT_RELOAD_SCENARIO)


def test_selector_waits_to_reload_stories_until_a_switch_during_verification_confirms_binding():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_DURING_VERIFY_RELOADS_AFTER_CONFIRM_SCENARIO)


def test_selector_rechecks_a_writing_receipt_after_it_is_reopened():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_WRITING_REOPEN_SCENARIO)


def test_selector_prompts_for_a_newer_receipt_after_publishing_an_older_one():
    _run_node(_OPTIONS_HARNESS + _CAST_PUBLISH_OLDER_RECEIPT_CONTINUES_PROMPT_SCENARIO)


def test_selector_offers_newer_receipt_recheck_after_publishing_older_one_when_read_fails():
    _run_node(_OPTIONS_HARNESS + _CAST_PUBLISH_OLDER_RECEIPT_RECHECK_AFTER_FAILURE_SCENARIO)


def test_selector_releases_the_published_receipt_after_switching_stories():
    _run_node(_OPTIONS_HARNESS + _CAST_SWITCH_STORY_RELEASES_PUBLISHED_RECEIPT_SCENARIO)


def test_selector_check_later_still_refreshes_published_archives():
    _run_node(_OPTIONS_HARNESS + _CAST_PUBLISH_OLDER_RECEIPT_CHECK_LATER_REFRESHES_ARCHIVES_SCENARIO)


def test_selector_releases_a_receipt_when_cold_archive_publish_is_still_pending():
    _run_node(_OPTIONS_HARNESS + _CAST_PUBLIC_PUBLISH_STILL_PENDING_SCENARIO)


def test_selector_reports_a_pending_public_archive_after_the_first_save():
    _run_node(_OPTIONS_HARNESS + _CAST_ARCHIVE_SAVE_PUBLIC_STILL_PENDING_SCENARIO)


def test_selector_old_archive_check_does_not_close_a_new_confirmation_modal():
    _run_node(_OPTIONS_HARNESS + _CAST_OLD_READ_KEEPS_NEW_MODAL_SCENARIO)
