'use strict';

// 悬浮窗里办这件事的使魔：画哪一只猫（职业）、第二行写谁（职能）、鼠标移上去的全称（职能加名片标题）、
// 办完升了级的那一行写「升到 Lv.N」（task.familiar，后端从台账里数出来）。
// 在 vm 里跑 common-ui-hud.js 的真实源码：AgentHUD._toHudTask 把一件任务换成悬浮窗认的差事。

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const HUD_SOURCE = fs.readFileSync(path.join(PROJECT_ROOT, 'static/common-ui-hud.js'), 'utf8');
const WORDS = JSON.parse(fs.readFileSync(path.join(PROJECT_ROOT, 'static/locales/en.json'), 'utf8'));

function lookup(key) {
    let found = WORDS;
    for (const part of key.split('.')) {
        found = found && typeof found === 'object' ? found[part] : undefined;
    }
    return typeof found === 'string' ? found : key;
}

function load({ translate = lookup } = {}) {
    const document = {
        baseURI: 'http://127.0.0.1:48911/',
        body: null,
        head: { appendChild() {} },
        createElement: () => ({ style: {}, dataset: {}, setAttribute() {}, appendChild() {} }),
        getElementById: () => null,
        querySelectorAll: () => []
    };
    const window = {
        innerWidth: 1600, innerHeight: 900,
        location: { href: 'http://127.0.0.1:48911/', origin: 'http://127.0.0.1:48911' },
        addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
        localStorage: { getItem: () => null, setItem() {} },
        t: translate
    };
    const context = vm.createContext({
        window, document, localStorage: window.localStorage, URL, console, setTimeout, clearTimeout,
        screen: { width: 1920, height: 1080 }, navigator: { userAgent: 'node' }, performance: { now: () => 0 }
    });
    vm.runInContext(HUD_SOURCE, context, { filename: 'common-ui-hud.js' });
    return window.AgentHUD;
}

const familiar = (over = {}) => ({ session_id: 's1', preset: 'scout', title: 'links', level: 5, leveled: false, ...over });
const task = (over = {}) => ({ id: 'c1', type: 'task_agent', status: 'running', familiar: familiar(), ...over });

test('a familiar is called by what it is, with the title on its card', () => {
    const hud = load();
    assert.equal(hud._familiarName(task()), 'Scout cat "links"');
    assert.equal(hud._familiarName(task({ familiar: familiar({ title: '' }) })), 'Scout cat');
    // One made from a template of the user's has no word of its own here: it is a familiar.
    assert.equal(hud._familiarName(task({ familiar: familiar({ preset: 'translator', title: '' }) })), 'Familiar');
    // What is no name of a preset is never looked up as a key.
    assert.equal(hud._familiarName(task({ familiar: familiar({ preset: '../x', title: 't' }) })), 'Familiar "t"');
    // Nobody is known to work on it (yet): as before.
    assert.equal(hud._familiarName(task({ familiar: null })), 'Familiar');
    assert.equal(hud._familiarName({ id: 'c2', type: 'task_agent' }), 'Familiar');
});

test('the row draws the cat of the familiar, says what it is, and its full name on hover', () => {
    const hud = load();
    const row = hud._toHudTask(task());
    assert.equal(row.kind, 'familiar');
    assert.equal(row.role, 'scout');
    assert.equal(row.who, 'Scout cat');
    assert.equal(row.whoFull, 'Scout cat "links"');
    // One made from a template of the user's: drawn as the general cat, called a familiar.
    const custom = hud._toHudTask(task({ familiar: familiar({ preset: 'translator', title: '' }) }));
    assert.equal(custom.role, 'general');
    assert.equal(custom.who, 'Familiar');
    // Nobody works on it yet: a cat that sleeps, with nobody named.
    const unassigned = hud._toHudTask({ id: 'c9', type: 'task', status: 'queued', params: { description: 'x' } });
    assert.equal(unassigned.kind, 'none');
    assert.equal(unassigned.who, '');
    // A plugin is a puzzle piece, called by its name.
    const plugin = hud._toHudTask({ id: 'p1', type: 'user_plugin', status: 'running', params: { plugin_id: 'w', plugin_name: 'Weather' }, familiar: familiar() });
    assert.equal(plugin.kind, 'plugin');
    assert.equal(plugin.who, 'Weather');
});

test('the level reached is told on the row of the task that brought it, once it is done', () => {
    const hud = load();
    assert.equal(hud._toHudTask(task()).level, undefined);
    assert.equal(hud._toHudTask(task({ status: 'completed', familiar: familiar({ level: 6, leveled: true }) })).level, 6);
    // The level this task brought, which is not the one the familiar has reached since.
    assert.equal(hud._toHudTask(task({ status: 'completed', familiar: familiar({ level: 8, leveled: true, reached: 6 }) })).level, 6);
    assert.equal(hud._toHudTask(task({ status: 'running', familiar: familiar({ level: 8, leveled: true, reached: 6 }) })).level, undefined);
    for (const reached of [0, 1.5, 'x', null]) {
        assert.equal(hud._toHudTask(task({ status: 'completed', familiar: familiar({ level: 8, leveled: true, reached }) })).level, 8);
    }
    assert.equal(hud._toHudTask(task({ status: 'completed' })).level, undefined);
    assert.equal(hud._toHudTask(task({ status: 'completed', familiar: null })).level, undefined);
});

test('where the page has no words yet, the row still says something', () => {
    const hud = load({ translate: (key) => key });
    // Falls back to the HUD's own words, never to a key: in short on the row and in full in its tooltip alike.
    assert.equal(hud._familiarName(task()), '使魔 "links"');
    assert.equal(hud._toHudTask(task()).who, '使魔');
    assert.ok(!hud._toHudTask(task()).whoFull.includes('agent.taskHud'));
    assert.equal(hud._toHudTask(task({ status: 'completed', familiar: familiar({ leveled: true }) })).level, 5);
});

test('every language names the eight kinds of familiar and the level reached', () => {
    for (const lang of ['en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW']) {
        const words = JSON.parse(fs.readFileSync(path.join(PROJECT_ROOT, `static/locales/${lang}.json`), 'utf8')).agent.taskHud;
        assert.deepEqual(Object.keys(words.roles).sort(), ['boss', 'general', 'inspector', 'messenger', 'planner', 'scout', 'shadow', 'worker'], lang);
        assert.ok(Object.values(words.roles).every((word) => typeof word === 'string' && word.trim()), lang);
        assert.ok(typeof words.levelUp === 'string' && words.levelUp.trim(), lang);
        // The words of the HUD since its 2026-12 redesign: every one in every language.
        for (const key of ['panelTitle', 'summaryRunning', 'summaryWaiting', 'summaryQueued', 'summaryJoiner', 'summaryAllDone',
            'lineWaiting', 'lineDone', 'lineFailed', 'lineBlocked', 'lineUnassigned', 'lineQueued', 'lineCancelled',
            'levelReached', 'stepOf', 'openPower', 'stopAll', 'stopOne', 'dismissOne', 'expand', 'collapse', 'moreTasks', 'resizeHint']) {
            assert.ok(typeof words[key] === 'string' && words[key].length, `${lang} ${key}`);
        }
        for (const [key, vars] of [['summaryRunning', ['count']], ['summaryWaiting', ['count']], ['summaryQueued', ['count']], ['levelReached', ['level']], ['stepOf', ['step', 'total']], ['moreTasks', ['count']]]) {
            for (const name of vars) assert.ok(words[key].includes(`{{${name}}}`), `${lang} ${key} keeps {{${name}}}`);
        }
    }
});
