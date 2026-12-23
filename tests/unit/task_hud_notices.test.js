'use strict';

// 只给悬浮窗的一句话（插件推给 HUD 的、磁盘快满这类程序自己的提醒）：说哪一句、说多久、什么时候等着。
// 在 vm 里跑 common-ui-hud.js 的真实源码，时钟和画面（agent-hud-view.js）换成假的；
// 画面的样子在 tests/frontend/test_agent_task_hud_motion.py 里用真浏览器看。

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const HUD_SOURCE = fs.readFileSync(path.resolve(__dirname, '..', '..', 'static/common-ui-hud.js'), 'utf8');
const WEATHER = { kind: 'plugin', id: 'weather', name: '天气查询' };
const DISK = { kind: 'system', id: 'low_disk', name: '' };
const LONG = '磁盘 D: 只剩 1.2 GB，喵能力先不接新任务，定时任务也先不跑。腾到 5 GB 以上就恢复，可以去喵能力控制台「设置」里的「存储」清理。';

function load({ bodyClass = [], words = {} } = {}) {
    const clock = { now: 1_800_000_000_000 };
    const storage = new Map();
    const ticks = new Set();
    const element = { style: {}, dataset: {}, classList: { contains: () => false, remove() {}, add() {} }, setAttribute() {}, appendChild() {}, remove() {}, querySelector: () => null };
    const body = { classList: { contains: (name) => bodyClass.includes(name), toggle() {} }, appendChild() {} };
    const document = {
        baseURI: 'http://127.0.0.1:48911/', body, head: { appendChild() {} }, hidden: false,
        createElement: () => element, getElementById: (id) => (id === 'agent-task-hud' ? element : null), querySelectorAll: () => []
    };
    const localStorage = { getItem: (key) => (storage.has(key) ? storage.get(key) : null), setItem: (key, value) => storage.set(key, String(value)) };
    const window = {
        innerWidth: 1600, innerHeight: 900, localStorage,
        location: { href: 'http://127.0.0.1:48911/', origin: 'http://127.0.0.1:48911' },
        addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
        t: (key, params) => (typeof words[key] === 'function' ? words[key](params) : words[key] || key)
    };
    const context = vm.createContext({
        window, document, localStorage, URL, console, setTimeout, clearTimeout,
        setInterval: (run) => { ticks.add(run); return run; }, clearInterval: (run) => ticks.delete(run),
        screen: { width: 1920, height: 1080 }, navigator: { userAgent: 'node' }, performance: { now: () => 0 }, __clock: clock
    });
    vm.runInContext('Date.now = () => __clock.now;', context);
    vm.runInContext(HUD_SOURCE, context, { filename: 'common-ui-hud.js' });
    const hud = window.AgentHUD;
    // What the real view answers: one that only has a notice to say comes out folded, whatever the user keeps.
    const view = {
        tasks: [], open: false, held: false, content: false, busy: false, frozen: null, sets: 0,
        setTasks(list) { if (view.frozen) { view.frozen = list; return; } view.tasks = list; view.sets += 1; },
        setPresence() {}, relayout() {}, destroy() {}, isReduced: () => true,
        isShown: () => view.tasks.length > 0, isOpen: () => view.open,
        isHeld: () => view.held,
        isSaying: (id, text) => (view.open ? !view.content : !view.busy)
            && view.tasks.some((t) => t.id === id && t.title === text && (view.open || t.speaking))
    };
    hud._view = view;
    hud._hudAllowed = true;
    const pass = (ms) => { for (let t = 0; t < ms; t += 250) { clock.now += 250; [...ticks].forEach((run) => run()); } };
    const said = () => Array.from(view.tasks).filter((t) => t.kind === 'notice').map((t) => t.title);   // an array of this side of the vm
    return { hud, view, clock, ticks, storage, document, pass, said };
}

test('it is said for four seconds and then leaves, and nothing keeps ticking', () => {
    const { hud, view, pass, said, ticks } = load();
    assert.equal(hud.showNotice(WEATHER, '  今晚有大风，记得关窗 '), true);
    const shown = view.tasks[0];
    assert.deepEqual([shown.kind, shown.status, shown.who, shown.title, shown.icon, shown.speaking, shown.detail],
        ['notice', 'note', '天气查询', '今晚有大风，记得关窗', 'puzzle', true, false]);
    pass(3750);
    assert.deepEqual(said(), ['今晚有大风，记得关窗']);
    pass(250);
    assert.deepEqual(said(), []);
    assert.equal(ticks.size, 0);
});

test('a long sentence stays as long as it takes to read, twelve seconds at most', () => {
    const { hud, pass, said } = load();
    hud.showNotice(DISK, LONG);
    pass(6000);
    assert.deepEqual(said(), [LONG]);
    pass(6000);
    assert.deepEqual(said(), []);
    const other = load();
    other.hud.showNotice(DISK, LONG.repeat(5));
    other.pass(11750);
    assert.equal(other.said().length, 1);
    other.pass(250);
    assert.equal(other.said().length, 0);
});

test('what NekoPower says of itself is signed by it, in the language of the page', () => {
    const { hud, view } = load({ words: { 'agent.taskHud.panelTitle': 'NekoPower' } });
    hud.showNotice(DISK, 'Disk D: is almost full.');
    assert.deepEqual([view.tasks[0].who, view.tasks[0].icon], ['NekoPower', 'bolt']);
});

test('what looks like a placeholder in the title of a task stays as it was written', () => {
    const { hud } = load({ words: { 'k.filled': (given) => `「${given.title}」停下了，被拒 ${given.turns} 轮。`, 'k.raw': '「{{title}}」停下了，被拒 {{turns}} 轮。' } });
    const say = (key, title) => hud._renderUiNotice({ parts: [{ key, params: { title, turns: 3 }, fallback: '' }] });
    // The page's own i18n has filled it in: what is left in braces is the title's.
    assert.equal(say('k.filled', 'Fix {turns} and {{turns}} placeholders'), '「Fix {turns} and {{turns}} placeholders」停下了，被拒 3 轮。');
    // One that did not is still filled in here, whatever the title looks like.
    assert.equal(say('k.raw', 'Fix the tests'), '「Fix the tests」停下了，被拒 3 轮。');
    assert.equal(say('k.raw', 'Fix {{title}} and {turns}'), '「Fix {{title}} and {turns}」停下了，被拒 3 轮。');
});

test('news of the same plugin while one is said: the newest follows it, those in between are skipped', () => {
    const { hud, pass, said } = load();
    hud.showNotice(WEATHER, '第一句');
    pass(1000);
    hud.showNotice(WEATHER, '第二句');
    hud.showNotice(WEATHER, '第三句');
    assert.deepEqual(said(), ['第一句']);
    pass(3000);
    assert.deepEqual(said(), ['第三句']);
    pass(4000);
    assert.deepEqual(said(), []);
});

test('two sources take turns, one at a time', () => {
    const { hud, pass, said } = load();
    hud.showNotice(WEATHER, '今晚有大风');
    hud.showNotice(DISK, '磁盘快满了');
    assert.deepEqual(said(), ['今晚有大风']);
    pass(4000);
    assert.deepEqual(said(), ['磁盘快满了']);
    pass(4000);
    assert.deepEqual(said(), []);
});

test('a talkative plugin comes out three times a minute at most, then with its newest only', () => {
    const { hud, clock, pass, said } = load();
    const start = clock.now;
    const heard = [];
    for (let i = 0; i < 55; i += 1) {
        hud.showNotice(WEATHER, `第 ${i} 句`);
        pass(1000);
        const [text] = said();
        if (text && heard[heard.length - 1] !== text) heard.push(text);
    }
    assert.equal(heard.length, 3, heard.join('、'));
    assert.deepEqual(said(), []);
    // Another source is not held up by it.
    hud.showNotice(DISK, '磁盘快满了');
    assert.deepEqual(said(), ['磁盘快满了']);
    pass(5000);
    assert.deepEqual(said(), ['第 54 句']);
    assert.ok(clock.now - start >= 60000);
});

test('too many sources at once: plugins make room, the disk notice does not', () => {
    const { hud } = load();
    hud.showNotice({ kind: 'plugin', id: 'p0', name: 'p0' }, 'p0');
    hud.showNotice(DISK, '磁盘快满了');
    for (let i = 1; i < 6; i += 1) hud.showNotice({ kind: 'plugin', id: 'p' + i, name: 'p' + i }, 'p' + i);
    assert.deepEqual(Array.from(hud._notices, (n) => n.text), ['p0', '磁盘快满了', 'p4', 'p5']);
});

test('a plugin for which there is no room left is told so, and what waits stays as it was', () => {
    const { hud } = load();
    const system = (id) => ({ kind: 'system', id, name: '' });
    for (const id of ['s0', 's1', 's2', 's3']) assert.equal(hud.showNotice(system(id), id), true);
    assert.equal(hud.showNotice(WEATHER, '今晚有大风'), false);
    assert.deepEqual(Array.from(hud._notices, (n) => n.text), ['s0', 's1', 's2', 's3']);
    // One of their own is still taken: the oldest of those waiting makes room.
    assert.equal(hud.showNotice(system('s4'), 's4'), true);
    assert.deepEqual(Array.from(hud._notices, (n) => n.text), ['s0', 's2', 's3', 's4']);
});

test('the pointer on it, or a bubble busy with something else, stops its time', () => {
    const { hud, view, pass, said } = load();
    hud.showNotice(WEATHER, '今晚有大风');
    pass(3000);
    view.held = true;
    pass(20000);
    assert.equal(said().length, 1);
    view.held = false;
    view.busy = true;
    pass(20000);
    assert.equal(said().length, 1);
    view.busy = false;
    pass(1000);
    assert.equal(said().length, 0);
    // A pointer that never says it left does not keep it for ever.
    hud.showNotice(WEATHER, '又一句');
    view.held = true;
    pass(60500);
    assert.equal(said().length, 0);
});

test('time it cannot be seen counts for nothing: a bubble busy for minutes does not use it up, ten minutes do', () => {
    const { hud, view, pass, said } = load();
    hud.showNotice(WEATHER, '今晚有大风');
    view.busy = true;
    pass(300000);
    view.busy = false;
    pass(3750);
    assert.deepEqual(said(), ['今晚有大风']);
    pass(250);
    assert.deepEqual(said(), []);
    // The pointer left on another cat for good: given up like any other that cannot be seen.
    view.busy = true;
    view.held = true;
    hud.showNotice(WEATHER, '又一句');
    pass(600250);
    assert.equal(hud._notices.length, 0);
});

test('one that has never been seen is given up ten minutes after it came, also when its turn had come', () => {
    const { hud, view, pass } = load();
    view.busy = true;
    hud.showNotice(WEATHER, '今晚有大风');
    pass(300000);
    hud.showNotice(DISK, '磁盘快满了');
    pass(300250);
    assert.deepEqual(Array.from(hud._notices, (n) => [n.text, n.speaking]), [['磁盘快满了', true]]);
    pass(300000);
    assert.equal(hud._notices.length, 0);
});

test('in the open panel every one has a row, as long as a finished task while there is work', () => {
    const { hud, view, pass, said } = load();
    hud._activeTasks = [{ id: 'c1', type: 'task_agent', status: 'running', params: { description: '整理下载文件夹' } }];
    view.open = true;
    view.setTasks(hud._hudTasksNow());
    hud.showNotice(WEATHER, '今晚有大风');
    hud.showNotice(DISK, '磁盘快满了');
    assert.deepEqual(said(), ['今晚有大风', '磁盘快满了']);
    // News of the same plugin takes the place of its row at once.
    hud.showNotice(WEATHER, '风停了');
    assert.deepEqual(said(), ['风停了', '磁盘快满了']);
    pass(20000);
    assert.equal(said().length, 2);
    pass(5500);
    assert.equal(said().length, 0);
});

test('in the open panel too, a pointer that never says it left does not keep the rows for ever', () => {
    const { hud, view, pass, said } = load();
    hud._activeTasks = [{ id: 'c1', type: 'task_agent', status: 'running', params: {} }];
    view.open = true;
    view.held = true;
    view.setTasks(hud._hudTasksNow());
    hud.showNotice(WEATHER, '今晚有大风');
    pass(60000);
    assert.equal(hud._notices[0].rowLeft, hud.TERMINAL_LINGER_MS);
    pass(24000);
    assert.equal(said().length, 1);
    pass(1500);
    assert.equal(said().length, 0);
});

test('read in the open panel, it is not said again once the panel is folded', () => {
    const { hud, view, pass, said } = load();
    hud._activeTasks = [{ id: 'c1', type: 'task_agent', status: 'running', params: {} }];
    view.open = true;
    view.setTasks(hud._hudTasksNow());
    hud.showNotice(WEATHER, '今晚有大风');
    pass(5000);
    assert.equal(said().length, 1);
    view.open = false;
    pass(250);
    assert.equal(said().length, 0);
});

test('back just before the ten minutes are up: its row still stays as long as any other', () => {
    const { hud, view, document, pass, said } = load();
    hud._activeTasks = [{ id: 'c1', type: 'task_agent', status: 'running', params: {} }];
    view.open = true;
    view.setTasks(hud._hudTasksNow());
    document.hidden = true;
    hud.showNotice(WEATHER, '今晚有大风');
    pass(599000);
    document.hidden = false;
    pass(24000);
    assert.deepEqual(said(), ['今晚有大风']);
    pass(1500);
    assert.deepEqual(said(), []);
});

test('while the open list is not redrawn (an answer on its way, text being composed) a new row does not use up its time', () => {
    const { hud, view, pass, said } = load();
    hud._activeTasks = [{ id: 'c1', type: 'task_agent', status: 'running', params: {} }];
    view.open = true;
    view.setTasks(hud._hudTasksNow());
    hud.showNotice(WEATHER, '今晚有大风');
    pass(5000);
    view.frozen = view.tasks;
    hud.showNotice(WEATHER, '风停了');
    hud.showNotice(DISK, '磁盘快满了');
    pass(60000);
    assert.deepEqual(said(), ['今晚有大风']);
    view.tasks = view.frozen;
    view.frozen = null;
    assert.deepEqual(said(), ['风停了', '磁盘快满了']);
    pass(24750);
    assert.equal(said().length, 2);
    pass(250);
    assert.equal(said().length, 0);
});

test('a plugin page over the list: the rows cannot be seen, so their time does not run', () => {
    const { hud, view, pass, said } = load();
    view.tasks = [{ id: 'x' }];
    view.open = true;
    view.content = true;
    hud.showNotice(WEATHER, '今晚有大风');
    pass(30000);
    assert.equal(said().length, 1);
    view.content = false;
    pass(4000);
    assert.equal(said().length, 0);
});

test('the x on its row takes it away', async () => {
    const { hud, view, said } = load();
    view.tasks = [{ id: 'x' }];
    view.open = true;
    hud.showNotice(WEATHER, '今晚有大风');
    assert.equal(await hud._stopHudTask(view.tasks.find((t) => t.kind === 'notice')), true);
    assert.deepEqual(said(), []);
});

test('the x on a row that is out of date does not take away the newer one nobody has seen', async () => {
    const { hud, view, said } = load();
    view.tasks = [{ id: 'x' }];
    view.open = true;
    hud.showNotice(WEATHER, '今晚有大风');
    const old = view.tasks.find((t) => t.kind === 'notice');
    hud.showNotice(WEATHER, '风停了');   // the view still shows the old row while an answer is on its way
    assert.equal(await hud._stopHudTask(old), false);
    assert.deepEqual(said(), ['风停了']);
    assert.equal(await hud._stopHudTask(view.tasks.find((t) => t.kind === 'notice')), true);
    assert.deepEqual(said(), []);
});

test('the HUD switched off by the user: nothing comes out, nothing is kept', () => {
    const { hud, storage, pass, said } = load();
    storage.set('neko-agent-taskhud-visible', 'false');
    assert.equal(hud.showNotice(WEATHER, '今晚有大风'), false);
    storage.set('neko-agent-taskhud-visible', 'true');
    pass(1000);
    assert.deepEqual(said(), []);
    // Switched off while it waits.
    hud._hudAllowed = false;
    hud.showNotice(WEATHER, '今晚有大风');
    storage.set('neko-agent-taskhud-visible', 'false');
    pass(250);
    assert.equal(hud._notices.length, 0);
});

test('while the HUD is put away for now it waits, says when it was, and is given up after ten minutes', () => {
    const { hud, view, pass, said } = load();
    hud._hudAllowed = false;
    hud.showNotice(DISK, '磁盘快满了');
    pass(120000);
    assert.deepEqual(said(), []);
    hud._hudAllowed = true;
    pass(250);
    assert.deepEqual(said(), ['磁盘快满了']);
    assert.match(view.tasks[0].when, /\d/);
    pass(4000);
    hud._hudAllowed = false;
    hud.showNotice(WEATHER, '今晚有大风');
    pass(600500);
    assert.equal(hud._notices.length, 0);
});

test('put away half way through: the rest is said when the HUD is back, unless that took ten minutes', () => {
    for (const away of ['tab', 'cat']) {
        const { hud, view, document, pass, said } = load();
        const show = (on) => { if (away === 'tab') document.hidden = !on; else hud._hudAllowed = on; };
        hud.showNotice(DISK, '磁盘快满了');
        pass(1000);
        show(false);
        pass(120000);
        show(true);
        pass(2000);
        assert.deepEqual(said(), ['磁盘快满了'], away);
        assert.notEqual(view.tasks[0].when, '');
        pass(1250);
        assert.deepEqual(said(), [], away);
        hud.showNotice(DISK, '又满了');
        pass(1000);
        show(false);
        pass(600000);
        show(true);
        pass(250);
        assert.deepEqual(said(), [], away);
    }
});

test('put away half way through for too long: newer news of the same plugin is judged by its own time', () => {
    const { hud, document, pass, said } = load();
    hud.showNotice(WEATHER, '旧的');
    pass(1000);
    document.hidden = true;
    pass(540000);
    hud.showNotice(WEATHER, '新的');
    pass(120000);
    document.hidden = false;
    pass(250);
    assert.deepEqual(said(), ['新的']);
    pass(4000);
    assert.deepEqual(said(), []);
});

test('news that waited too long behind one still being said is given up as well', () => {
    const { hud, document, pass, said } = load();
    hud.showNotice(WEATHER, LONG);
    pass(1000);
    hud.showNotice(WEATHER, '第二句');
    document.hidden = true;
    pass(540000);
    document.hidden = false;
    pass(1000);
    document.hidden = true;
    pass(120000);
    document.hidden = false;
    pass(250);
    const heard = new Set();
    for (let i = 0; i < 48; i += 1) { said().forEach((text) => heard.add(text)); pass(250); }
    assert.deepEqual([...heard], [LONG]);
    assert.equal(hud._notices.length, 0);
});

test('a finished task carries the moment it ended, not the moment it was drawn', () => {
    const { hud, clock } = load();
    hud._taskTerminalAt = { a: clock.now, b: clock.now };
    const task = (id, more) => ({ id, type: 'task_agent', status: 'completed', params: {}, ...more });
    assert.equal(hud._toHudTask(task('a', { terminal_at: clock.now - 700 })).endedAt, clock.now - 700);
    assert.equal(hud._toHudTask(task('b')).endedAt, clock.now);
    assert.equal(hud._toHudTask(task('c', { status: 'running' })).endedAt, 0);
});

test('the native chat window leaves it to the pet window', () => {
    const { hud, view } = load({ bodyClass: ['electron-chat-window', 'neko-electron-runtime'] });
    assert.equal(hud.showNotice(WEATHER, '今晚有大风'), false);
    assert.equal(view.tasks.length, 0);
});

test('nothing to say, or no sender: not taken', () => {
    const { hud } = load();
    assert.equal(hud.showNotice(WEATHER, '   '), false);
    assert.equal(hud.showNotice(null, '今晚有大风'), false);
});
