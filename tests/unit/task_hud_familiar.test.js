'use strict';

// 悬浮窗任务卡上办这件事的使魔：职能叫法、名片标题和等级（task.familiar，后端从台账里数出来）。
// 在 vm 里跑 common-ui-hud.js 的真实源码，用一个只够用的假 DOM。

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

function element(className = '') {
    const node = {
        className, textContent: '', title: '', style: {}, children: [], parentNode: null,
        appendChild(child) { child.parentNode = node; node.children.push(child); return child; },
        insertBefore(child, before) {
            child.parentNode = node;
            const at = before ? node.children.indexOf(before) : -1;
            if (at < 0) node.children.push(child); else node.children.splice(at, 0, child);
            return child;
        },
        remove() {
            if (node.parentNode) node.parentNode.children = node.parentNode.children.filter((item) => item !== node);
            node.parentNode = null;
        },
        querySelector(selector) {
            const wanted = selector.replace(/^\./, '');
            for (const child of node.children) {
                if (child.className === wanted) return child;
                const below = child.querySelector(selector);
                if (below) return below;
            }
            return null;
        }
    };
    return node;
}

function load({ translate = lookup } = {}) {
    const document = {
        baseURI: 'http://127.0.0.1:48911/',
        body: null,
        head: { appendChild() {} },
        createElement: () => element(),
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

function header() {
    const left = element('task-card-header-left');
    const label = left.appendChild(element('task-type-label'));
    label.appendChild(element('task-type-name')).textContent = 'Familiar';
    left.appendChild(element('task-status-badge'));
    return left;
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

test('the level is told plainly, and as a level reached on the card of the task that brought it', () => {
    const hud = load();
    assert.equal(hud._familiarLevelText(task()), 'Lv.5');
    assert.equal(hud._familiarLevelText(task({ status: 'completed', familiar: familiar({ level: 6, leveled: true }) })), 'Level up Lv.6');
    // The level this task brought, which is not the one the familiar has reached since.
    assert.equal(hud._familiarLevelText(task({ status: 'completed', familiar: familiar({ level: 8, leveled: true, reached: 6 }) })), 'Level up Lv.6');
    assert.equal(hud._familiarLevelText(task({ status: 'running', familiar: familiar({ level: 8, leveled: true, reached: 6 }) })), 'Lv.8');
    for (const reached of [0, 1.5, 'x', null]) {
        assert.equal(hud._familiarLevelText(task({ status: 'completed', familiar: familiar({ level: 8, leveled: true, reached }) })), 'Level up Lv.8');
    }
    // Only once it is done, and only the one that brought it.
    assert.equal(hud._familiarLevelText(task({ status: 'running', familiar: familiar({ level: 6, leveled: true }) })), 'Lv.6');
    assert.equal(hud._familiarLevelText(task({ status: 'completed' })), 'Lv.5');
    for (const level of [0, -1, 1.5, 'x', null, undefined]) {
        assert.equal(hud._familiarLevelText(task({ familiar: familiar({ level }) })), '');
    }
    assert.equal(hud._familiarLevelText(task({ familiar: null })), '');
});

test('the card of a task shows who works on it, and follows what it is told later', () => {
    const hud = load();
    const left = header();

    hud._syncTaskFamiliar(left, task());
    const name = left.querySelector('.task-type-name');
    let chip = left.querySelector('.task-familiar-level');
    assert.equal(name.textContent, 'Scout cat "links"');
    assert.equal(name.parentNode.title, 'Scout cat "links"');
    assert.equal(chip.textContent, 'Lv.5');
    // Between the name and the status.
    assert.deepEqual(left.children.map((item) => item.className), ['task-type-label', 'task-familiar-level', 'task-status-badge']);

    hud._syncTaskFamiliar(left, task({ status: 'completed', familiar: familiar({ level: 6, leveled: true }) }));
    chip = left.querySelector('.task-familiar-level');
    assert.equal(chip.textContent, 'Level up Lv.6');
    assert.equal(left.children.filter((item) => item.className === 'task-familiar-level').length, 1);
    const reached = chip.style.color;

    hud._syncTaskFamiliar(left, task({ status: 'completed' }));
    assert.equal(left.querySelector('.task-familiar-level').textContent, 'Lv.5');
    assert.notEqual(left.querySelector('.task-familiar-level').style.color, reached);

    // Nobody is known to work on it any more: the level goes, and it is a familiar again.
    hud._syncTaskFamiliar(left, task({ familiar: null }));
    assert.equal(left.querySelector('.task-familiar-level'), null);
    assert.equal(name.textContent, 'Familiar');
});

test('a task of a plugin is left as it is', () => {
    const hud = load();
    const left = header();
    left.querySelector('.task-type-name').textContent = 'Weather';
    hud._syncTaskFamiliar(left, { id: 'c3', type: 'user_plugin', status: 'running', familiar: familiar() });
    assert.equal(left.querySelector('.task-type-name').textContent, 'Weather');
    assert.equal(left.querySelector('.task-familiar-level'), null);
    // A card with no header to write to is passed over.
    hud._syncTaskFamiliar(null, task());
});

test('where the page has no words yet, the level is still told', () => {
    const hud = load({ translate: (key) => key });
    assert.equal(hud._familiarName(task()), 'agent.taskHud.typeTaskAgent "links"');
    assert.equal(hud._familiarLevelText(task({ status: 'completed', familiar: familiar({ leveled: true }) })).endsWith(' Lv.5'), true);
});

test('every language names the eight kinds of familiar and the level reached', () => {
    for (const lang of ['en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW']) {
        const words = JSON.parse(fs.readFileSync(path.join(PROJECT_ROOT, `static/locales/${lang}.json`), 'utf8')).agent.taskHud;
        assert.deepEqual(Object.keys(words.roles).sort(), ['boss', 'general', 'inspector', 'messenger', 'planner', 'scout', 'shadow', 'worker'], lang);
        assert.ok(Object.values(words.roles).every((word) => typeof word === 'string' && word.trim()), lang);
        assert.ok(typeof words.levelUp === 'string' && words.levelUp.trim(), lang);
    }
});
