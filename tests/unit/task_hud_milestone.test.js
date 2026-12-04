'use strict';

// 悬浮窗任务卡上使魔最近汇报的进展（task.milestone，使魔干活途中用 report 的 progress 报的一两句）：
// 在「正在做」那一行下面单独一行，办完、失败、卡住或叫停后不再显示。
// 在 vm 里跑 common-ui-hud.js 的真实源码，用一个只够用的假 DOM。

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const HUD_SOURCE = fs.readFileSync(path.join(PROJECT_ROOT, 'static/common-ui-hud.js'), 'utf8');

function element(className = '') {
    const node = {
        className, textContent: '', title: '', style: {}, children: [], parentNode: null, dataset: {},
        get nextSibling() {
            if (!node.parentNode) return null;
            const siblings = node.parentNode.children;
            return siblings[siblings.indexOf(node) + 1] || null;
        },
        // As in a real DOM, a node that is put somewhere is taken from where it was first.
        appendChild(child) { node.insertBefore(child, null); return child; },
        insertBefore(child, before) {
            if (child.parentNode) child.remove();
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

function load() {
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
        t: (key) => key
    };
    const context = vm.createContext({
        window, document, localStorage: window.localStorage, URL, console, setTimeout, clearTimeout,
        screen: { width: 1920, height: 1080 }, navigator: { userAgent: 'node' }, performance: { now: () => 0 }
    });
    vm.runInContext(HUD_SOURCE, context, { filename: 'common-ui-hud.js' });
    return window.AgentHUD;
}

function card() {
    const node = element('task-card');
    node.appendChild(element('task-card-header'));
    node.appendChild(element('task-card-desc'));
    node.appendChild(element('task-progress-row'));
    return node;
}

const names = (node) => node.children.map((child) => child.className);

test('the latest milestone is one line right under what the familiar is doing', () => {
    const hud = load();
    const node = card();

    hud._syncTaskMilestoneRow(node, { status: 'running', milestone: '  已扫描完 2,314 个文件，开始归档。 ' });

    assert.deepEqual(names(node), ['task-card-header', 'task-card-desc', 'task-card-milestone', 'task-progress-row']);
    const row = node.querySelector('.task-card-milestone');
    assert.equal(row.textContent, '\u{1F6A9} 已扫描完 2,314 个文件，开始归档。');
    assert.equal(row.title, '已扫描完 2,314 个文件，开始归档。');
    assert.equal(row.style.whiteSpace, 'nowrap');
    assert.equal(row.style.textOverflow, 'ellipsis');

    // A newer milestone takes the same row.
    hud._syncTaskMilestoneRow(node, { status: 'waiting_user', milestone: 'Sorting the videos.' });
    assert.equal(names(node).filter((name) => name === 'task-card-milestone').length, 1);
    assert.equal(node.querySelector('.task-card-milestone').textContent, '\u{1F6A9} Sorting the videos.');
});

test('with a question on the card it still goes right under what the familiar is doing', () => {
    const hud = load();
    const node = element('task-card');
    node.appendChild(element('task-card-header'));
    node.appendChild(element('task-card-desc'));
    node.appendChild(element('task-ask'));
    node.appendChild(element('task-progress-row'));

    hud._syncTaskMilestoneRow(node, { status: 'waiting_user', milestone: 'Half done.' });

    assert.deepEqual(names(node), ['task-card-header', 'task-card-desc', 'task-card-milestone', 'task-ask', 'task-progress-row']);
});

test('a milestone that came before what the familiar is doing moves under it once that comes', () => {
    const hud = load();
    const node = element('task-card');
    node.appendChild(element('task-card-header'));
    node.appendChild(element('task-progress-row'));

    // The milestone first, with no row of what it is doing yet.
    hud._syncTaskMilestoneRow(node, { status: 'running', milestone: 'Half done.' });
    assert.deepEqual(names(node), ['task-card-header', 'task-card-milestone', 'task-progress-row']);

    // Then what it is doing: the real description row goes before the progress row, and the
    // milestone row is put back under it on the same update.
    const task = { status: 'running', doing: 'bash: make', milestone: 'Half done.', params: { description: 'Build it' } };
    hud._syncTaskDescriptionRow(node, task, true);
    hud._syncTaskMilestoneRow(node, task);
    assert.deepEqual(names(node), ['task-card-header', 'task-card-desc', 'task-card-milestone', 'task-progress-row']);

    // Synced again with nothing new: it stays where it is, once.
    hud._syncTaskMilestoneRow(node, task);
    assert.deepEqual(names(node), ['task-card-header', 'task-card-desc', 'task-card-milestone', 'task-progress-row']);
});

test('without a description row it goes before the progress row', () => {
    const hud = load();
    const node = element('task-card');
    node.appendChild(element('task-card-header'));
    node.appendChild(element('task-progress-row'));

    hud._syncTaskMilestoneRow(node, { status: 'running', milestone: 'Half done.' });

    assert.deepEqual(names(node), ['task-card-header', 'task-card-milestone', 'task-progress-row']);
});

test('no milestone, or a task that is over, shows no milestone row', () => {
    const hud = load();
    for (const status of ['completed', 'failed', 'blocked', 'cancelled']) {
        const node = card();
        hud._syncTaskMilestoneRow(node, { status: 'running', milestone: 'Half done.' });
        hud._syncTaskMilestoneRow(node, { status, milestone: 'Half done.' });
        assert.equal(node.querySelector('.task-card-milestone'), null, status);
    }
    const node = card();
    hud._syncTaskMilestoneRow(node, { status: 'running' });
    hud._syncTaskMilestoneRow(node, { status: 'running', milestone: '   ' });
    assert.equal(node.querySelector('.task-card-milestone'), null);
    // The host says none as null once a task is over: a row that was there goes.
    hud._syncTaskMilestoneRow(node, { status: 'running', milestone: 'Half done.' });
    hud._syncTaskMilestoneRow(node, { status: 'queued', milestone: null });
    assert.equal(node.querySelector('.task-card-milestone'), null);
});

test('both the new card and the update of a card keep the milestone row in step', () => {
    // A card is put together by _createTaskCard and updated by _updateTaskCard: each must sync the row,
    // or a milestone that came after the card was made would never show.
    const calls = HUD_SOURCE.match(/this\._syncTaskMilestoneRow\(card, task\);/g) || [];
    assert.equal(calls.length, 2);
    for (const name of ['_createTaskCard', '_updateTaskCard']) {
        const start = HUD_SOURCE.indexOf(`window.AgentHUD.${name} = function`);
        assert.ok(start >= 0, name);
        const end = HUD_SOURCE.indexOf('\nwindow.AgentHUD.', start + 1);
        assert.ok(HUD_SOURCE.slice(start, end).includes('this._syncTaskMilestoneRow(card, task);'), name);
    }
});
