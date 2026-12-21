'use strict';

// 悬浮窗里一件差事的第三行：在办时是使魔最近汇报的进展（task.milestone，使魔干活途中用 report 的 progress 报的一两句，
// 小旗图标），结束了是结果（ui_notice 优先于 outcome_brief），补的那句没送到时是那句提示（危险色），等你回话时没有
// （下面挂着问答卡）。插件报了步数时第三行换成进度条（第二行写「第几步」）。
// 在 vm 里跑 common-ui-hud.js 的真实源码：AgentHUD._toHudTask 把一件任务换成悬浮窗认的差事（形状见 agent-hud-view.js 开头）。

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const HUD_SOURCE = fs.readFileSync(path.join(PROJECT_ROOT, 'static/common-ui-hud.js'), 'utf8');

function load() {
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
        t: (key) => key,
        // What a task asks is read by the HUD only where the module that answers it is there.
        NekoPowerAsk: { render() { return null; } }
    };
    const context = vm.createContext({
        window, document, localStorage: window.localStorage, URL, console, setTimeout, clearTimeout,
        screen: { width: 1920, height: 1080 }, navigator: { userAgent: 'node' }, performance: { now: () => 0 }
    });
    vm.runInContext(HUD_SOURCE, context, { filename: 'common-ui-hud.js' });
    return window.AgentHUD;
}

const task = (over = {}) => ({ id: 'c1', type: 'task_agent', status: 'running', params: { description: '整理下载文件夹' }, familiar: { preset: 'general', level: 2 }, ...over });

test('while it works, the third line is the latest milestone, trimmed', () => {
    const hud = load();
    const row = hud._toHudTask(task({ milestone: '  已扫描完 2,314 个文件，开始归档。 ', doing: '正在归档' }));
    assert.equal(row.status, 'running');
    assert.equal(row.note, '已扫描完 2,314 个文件，开始归档。');
    assert.equal(row.noteTone, '');
    // What it is doing is the second line, on its own.
    assert.equal(row.doing, '正在归档');
});

test('no milestone, or only blanks: no third line', () => {
    const hud = load();
    for (const milestone of [undefined, null, '', '   ', 42]) {
        assert.equal(hud._toHudTask(task({ milestone })).note, '', String(milestone));
    }
});

test('waiting for the user: the question card stands where the third line would be', () => {
    const hud = load();
    const row = hud._toHudTask(task({
        status: 'waiting_user', milestone: 'Half done.',
        question: { id: 'q1', kind: 'report', question: 'Which one do I keep?' }
    }));
    assert.equal(row.status, 'ask');
    assert.equal(row.note, '');
    assert.equal(row.ask.qid, 'q1');
    assert.equal(row.ask.taskId, 'c1');
});

test('once it is over, the third line is what came of it, never the old milestone', () => {
    const hud = load();
    for (const status of ['completed', 'failed', 'blocked', 'cancelled']) {
        const row = hud._toHudTask(task({ status, milestone: 'Half done.', outcome_brief: 'Sorted 23 files.' }));
        assert.equal(row.note, 'Sorted 23 files.', status);
    }
    assert.equal(hud._toHudTask(task({ status: 'cancelled', milestone: 'Half done.' })).note, '');
    assert.equal(hud._toHudTask(task({ status: 'queued', milestone: 'Half done.' })).note, '');
});

test('the sentence added to an answer that was not taken stands on the third line for a while, in the danger tone', () => {
    const hud = load();
    hud._askNotices = { c1: '回答送到了，补的那句没送到。' };
    const row = hud._toHudTask(task({ milestone: 'Half done.' }));
    assert.equal(row.note, '回答送到了，补的那句没送到。');
    assert.equal(row.noteTone, 'danger');
});

test('a plugin that tells its steps: the steps go to the bar, not to the third line', () => {
    const hud = load();
    const row = hud._toHudTask({ id: 'p1', type: 'user_plugin', status: 'running', params: { description: 'weather', plugin_name: '天气查询' }, step: 2, step_total: 5, progress: 0.4 });
    assert.equal(row.kind, 'plugin');
    assert.equal(row.who, '天气查询');
    assert.deepEqual([...row.steps], [2, 5]);
    assert.equal(row.progress, 0.4);
    // No steps told (or nonsense): none drawn.
    assert.equal(hud._toHudTask({ id: 'p2', type: 'user_plugin', status: 'running', step: 2, step_total: 0 }).steps, undefined);
    // A familiar's steps are not a plugin's: never shown as a bar.
    assert.equal(hud._toHudTask(task({ step: 1, step_total: 3 })).steps, undefined);
});
