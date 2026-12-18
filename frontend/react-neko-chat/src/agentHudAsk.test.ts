// @ts-nocheck -- runs the page's own scripts from disk with Node's modules, which this package's types leave out
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The task HUD with the question of a task that waits for the user drawn under its row: the scripts as
// the page loads them. static/common-ui-hud.js (AgentHUD) hands the tasks to the HUD's view
// (static/agent-hud/agent-hud-view.js), which draws them with the style library's controls
// (static/neko-ui.js); what a task asks is drawn and answered by frontend/app-shell/src/features/app-nekopower-ask.js.
// The system asks for reduced motion here, so the view puts everything in place at once (no Web Animations in jsdom).
const read = (file) => readFileSync(resolve(process.cwd(), '../../' + file), 'utf8');
const iconsSource = read('static/avatar/avatar-ui-icons.js');
const uiSource = read('static/neko-ui.js');
const viewSource = read('static/agent-hud/agent-hud-view.js');
const hudSource = read('static/common-ui-hud.js');
import { init as initAsk } from '../../app-shell/src/features/app-nekopower-ask.js';
// The page's own check of the tasks against the server (in `app-websocket.js`), cut out of its file:
// from where its state is declared to the next function after it.
const socketSource = read('static/app/app-websocket.js');
const reconcileStart = socketSource.indexOf('    let _agentTaskReconcileTimer = null;');
const reconcileEnd = socketSource.indexOf('}, 5000);', reconcileStart);
const reconcileSource = socketSource.slice(reconcileStart, socketSource.indexOf('}', reconcileEnd + 9) + 1);
// The page's helpers for the tasks it keeps (in `app-websocket.js`), cut out of its file: from the time an ended
// task stays shown to the check of the tasks against the server.
const helpersStart = socketSource.indexOf('    const AGENT_TASK_TERMINAL_LINGER_MS = 25000;');
const helpersSource = socketSource.slice(helpersStart, socketSource.indexOf('    function scheduleAgentTaskReconciliation()', helpersStart));
const taskHelpers = () => new Function(`${helpersSource}
 return { isLateWordOfDismissedTask, mergeActiveTasksSnapshot };`)();
// The page's handling of one `agent_task_update` push (in `app-websocket.js`), cut out of its file: from the task
// it brings to where the HUD is told about all the tasks.
const updateStart = socketSource.indexOf('                        var task = response.task || {};');
const updateSource = socketSource.slice(updateStart, socketSource.indexOf('                        var tasks3 = Array.from(window._agentTaskMap.values());', updateStart));
const onTaskUpdate = (pushed) => new Function('response', 'isStickyTerminalAgentTask', 'AGENT_TASK_TERMINAL_LINGER_MS', 'emitAgentTasksUpdated', 'isLateWordOfDismissedTask', updateSource)(
  { type: 'agent_task_update', task: pushed }, () => false, 25000, () => {}, taskHelpers().isLateWordOfDismissedTask);

const permission = (id = 'q1', command = 'npm test') => ({
  kind: 'permission', id, category: 'run_command', options: ['always', 'session', 'once', 'deny'],
  detail: { command }, line: `run the command ${command}`, line_cut: false,
});
const wordsAsk = (id = 'q5', question = 'Which file do I keep?') => ({
  kind: 'report', id, question,
});
const task = (id, over = {}) => ({
  id, status: 'running', type: 'task_agent', start_time: '2026-11-26T00:00:00Z', lanlan_name: 'Lan',
  params: { description: `task ${id}` }, question: null, ...over,
});

let hud;
function show(tasks) {
  hud._latestTasksData = { success: true, tasks };
  hud._doUpdateAgentTaskHUD();
}
// One row a task, in the list; what it asks hangs under the row in the same item.
const card = id => document.querySelector(`#agent-task-list > .nkh-item[data-task-id="${id}"]`);
const order = () => [...document.querySelectorAll('#agent-task-list > .nkh-item')].map(node => node.dataset.taskId);
const notice = id => card(id)?.querySelector('.nkh-l3[data-tone="danger"]');

beforeEach(() => {
  document.body.innerHTML = '';
  localStorage.clear();
  // Asked for less motion: the HUD jumps to each state, as it does for people who asked for that.
  window.matchMedia = query => ({ matches: /prefers-reduced-motion:\s*reduce/.test(query), media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
  delete window.AgentHUD;
  delete window.NekoPowerAsk;
  delete window.NekoHudView;
  delete window.NekoUI;
  delete window.NekoIcons;
  new Function(iconsSource)();
  new Function(uiSource)();
  new Function(viewSource)();
  initAsk();
  new Function(hudSource)();
  hud = window.AgentHUD;
});
afterEach(() => {
  vi.useRealTimers();
  if (hud && hud._view) hud._view.destroy();
  document.body.innerHTML = '';
});

describe('the task HUD and what a task asks', () => {
  it('draws the question of a task that waits for the user under its row, and of no other', () => {
    show([task('c1', { status: 'waiting_user', question: permission() }), task('c2')]);
    expect(card('c1').querySelector('.task-ask-line')?.textContent).toBe('run the command npm test');
    expect(card('c1').querySelector('.task-ask')?.dataset.tier).toBe('light');
    expect(card('c1').querySelector('[data-choice="once"]')).toBeTruthy();
    expect(card('c1').querySelector('.task-ask-input')).toBeNull();
    expect(card('c2').querySelector('.task-ask')).toBeNull();
    // The style library's buttons: 「只这一次」 is the main one and first, 「拒绝」 only words at the end.
    expect([...card('c1').querySelectorAll('[data-choice]')].map(n => n.dataset.choice)).toEqual(['once', 'session', 'always', 'deny']);
    expect(card('c1').querySelector('[data-choice="once"]').classList.contains('nk-btn--primary')).toBe(true);
    expect(card('c1').querySelector('[data-choice="deny"]').classList.contains('nk-btn--ghost')).toBe(true);
    // Free-text (words) exception keeps a 1-line input; light approvals stay input-free.
    show([
      task('c1', { status: 'waiting_user', question: wordsAsk('q5') }),
      task('c3', { type: 'user_plugin', status: 'waiting_user', question: permission('q7') }),
    ]);
    expect(card('c1').querySelector('.task-ask')?.dataset.tier).toBe('words');
    expect(card('c1').querySelector('.task-ask-input')).toBeTruthy();
    expect(card('c3').querySelector('[data-choice="once"]')).toBeTruthy();
    expect(card('c3').querySelector('.task-ask-input')).toBeNull();
  });

  it('leaves the line being typed into alone while the tasks are updated', () => {
    const waiting = task('c1', { status: 'waiting_user', question: wordsAsk('q1') });
    show([waiting, task('c2')]);
    const input = card('c1').querySelector('.task-ask-input');
    input.focus();
    input.value = 'use pn';
    // Another task moves on; this one is told again as it stands.
    show([{ ...waiting }, task('c2', { progress: 0.5 })]);
    show([{ ...waiting }, task('c2', { progress: 0.9 })]);
    expect(card('c1').querySelector('.task-ask-input')).toBe(input);
    expect(document.activeElement).toBe(input);
    expect(input.value).toBe('use pn');
  });

  it('does not move it while a word is being composed in it, and catches up once it is put in', () => {
    const waiting = task('c1', { status: 'waiting_user', question: wordsAsk('q1') });
    show([waiting, task('c2')]);
    const input = card('c1').querySelector('.task-ask-input');
    input.focus();
    const taken = [];
    const watch = new MutationObserver(records => records.forEach(record => taken.push(...record.removedNodes)));
    watch.observe(document.getElementById('agent-task-hud'), { childList: true, subtree: true });
    input.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
    show([{ ...waiting }, task('c2', { doing: 'reading the logs' })]);
    return Promise.resolve().then(async () => {
      // Taken out and put back is what breaks a word being composed: not while it is.
      expect(taken.some(node => node.contains && node.contains(input))).toBe(false);
      expect(card('c2').textContent).not.toContain('reading the logs');
      input.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }));
      await new Promise(done => setTimeout(done, 0));
      expect(card('c2').textContent).toContain('reading the logs');
      expect(card('c1').querySelector('.task-ask-input')).toBe(input);
      watch.disconnect();
    });
  });

  it('keeps it as well when another task comes or goes', () => {
    const waiting = task('c2', { status: 'waiting_user', question: wordsAsk('q2') });
    show([task('c1'), waiting]);
    const input = card('c2').querySelector('.task-ask-input');
    input.focus();
    input.value = 'use pn';
    // One more task, put after it; then a plugin's; then one before it goes.
    show([task('c1'), { ...waiting }, task('c3')]);
    show([task('c1'), { ...waiting }, task('c3'), task('p9', { type: 'user_plugin' })]);
    show([{ ...waiting }, task('c3'), task('p9', { type: 'user_plugin' })]);
    // The one that waits for you is the nearest to the sill; plugins sink below the familiars.
    expect(order()).toEqual(['c2', 'c3', 'p9']);
    expect(card('c2').querySelector('.task-ask-input')).toBe(input);
    expect(document.activeElement).toBe(input);
    expect(input.value).toBe('use pn');
  });

  it('takes what a task asks from the server when the word of it was missed', async () => {
    vi.useFakeTimers();
    const schedule = new Function(`${reconcileSource}
 return scheduleAgentTaskReconciliation;`)();
    const told = vi.fn();
    const hudUpdate = window.AgentHUD.updateAgentTaskHUD;
    window.AgentHUD.updateAgentTaskHUD = told;
    window._agentTaskMap = new Map([
      ['c1', task('c1', { status: 'waiting_user', question: permission('q1') })],
      ['c2', task('c2', { status: 'waiting_user', question: permission('q5') })],
      ['c3', task('c3')],
      ['c4', task('c4', { status: 'queued' })],
    ]);
    // The connection was away: c1 was answered and asks the next thing, c2 is back at work, c3 asks now.
    const server = [
      task('c1', { status: 'waiting_user', question: permission('q2', 'git push') }),
      task('c2', { status: 'running', question: null }),
      task('c3', { status: 'waiting_user', question: permission('q9') }),
      // Begun meanwhile, with nothing asked before or after.
      task('c4', { status: 'running' }),
    ];
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ tasks: server }) })));
    try {
      schedule();
      await vi.advanceTimersByTimeAsync(60000);
      const now = id => window._agentTaskMap.get(id);
      expect([now('c1').question.id, now('c2').status, now('c2').question, now('c3').question.id]).toEqual(['q2', 'running', null, 'q9']);
      expect(now('c4').status).toBe('running');
      expect(told).toHaveBeenCalled();
      // Nothing changed since: the HUD is not told again.
      told.mockClear();
      await vi.advanceTimersByTimeAsync(60000);
      expect(told).not.toHaveBeenCalled();
    } finally {
      window._agentTaskMap = new Map();
      await vi.advanceTimersByTimeAsync(60000);
      window.AgentHUD.updateAgentTaskHUD = hudUpdate;
      vi.unstubAllGlobals();
    }
  });

  it('does not go by what the server said of a task that the connection updated while it was asked', async () => {
    vi.useFakeTimers();
    const schedule = new Function(`${reconcileSource}
 return scheduleAgentTaskReconciliation;`)();
    const hudUpdate = window.AgentHUD.updateAgentTaskHUD;
    window.AgentHUD.updateAgentTaskHUD = vi.fn();
    window._agentTaskMap = new Map([['c1', task('c1')], ['c2', task('c2')]]);
    let release = () => {};
    const held = new Promise(resolve => { release = resolve; });
    // Read before either of them asked anything; answered after the connection said c1 asks.
    vi.stubGlobal('fetch', vi.fn(async () => { await held; return { ok: true, json: async () => ({ tasks: [task('c1'), task('c2', { status: 'waiting_user', question: permission('q2') })] }) }; }));
    try {
      schedule();
      await vi.advanceTimersByTimeAsync(5000);
      window._agentTaskMap.set('c1', task('c1', { status: 'waiting_user', question: permission('q1') }));
      release();
      await vi.advanceTimersByTimeAsync(100);
      // c1 keeps what the connection said (the line being typed into is not taken away); c2 is brought up to date.
      expect(window._agentTaskMap.get('c1').question.id).toBe('q1');
      expect(window._agentTaskMap.get('c2').question.id).toBe('q2');
    } finally {
      window._agentTaskMap = new Map();
      await vi.advanceTimersByTimeAsync(60000);
      window.AgentHUD.updateAgentTaskHUD = hudUpdate;
      vi.unstubAllGlobals();
    }
  });

  it('folds the question away once the answer is taken, and goes on as at work until the server says more', async () => {
    const sent = [];
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      sent.push([url, JSON.parse(init.body)]);
      return { ok: true, status: 200, json: async () => ({ success: true, note_taken: true }) };
    }));
    try {
      show([task('c1', { status: 'waiting_user', question: permission() })]);
      const once = card('c1').querySelector('[data-choice="once"]');
      once.click();
      // Lit at once (the pressed one), the others faded, the whole block takes no more presses.
      expect(once.classList.contains('is-chosen')).toBe(true);
      expect(card('c1').querySelector('.task-ask').dataset.answered).toBe('true');
      await new Promise(done => setTimeout(done, 0));
      await new Promise(done => setTimeout(done, 0));
      expect(sent).toEqual([['/api/agent/commissions/c1/answer', { question_id: 'q1', choice: 'once' }]]);
      expect(card('c1').querySelector('.task-ask')).toBeNull();
      expect(card('c1').querySelector('.nkh-row').dataset.status).toBe('running');
      // The server, a moment late, still says it waits with the same question: not drawn again.
      show([task('c1', { status: 'waiting_user', question: permission() })]);
      expect(card('c1').querySelector('.task-ask')).toBeNull();
      // A new question of it: drawn.
      show([task('c1', { status: 'waiting_user', question: permission('q2', 'git push') })]);
      expect(card('c1').querySelector('.task-ask').dataset.questionId).toBe('q2');
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('puts the question back as it was, saying why, when the answer was not taken', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 500, json: async () => ({}) })));
    try {
      show([task('c1', { status: 'waiting_user', question: permission() })]);
      const once = card('c1').querySelector('[data-choice="once"]');
      once.click();
      await new Promise(done => setTimeout(done, 0));
      await new Promise(done => setTimeout(done, 0));
      const box = card('c1').querySelector('.task-ask');
      expect(box).toBeTruthy();
      expect(box.dataset.answered).toBeUndefined();
      expect(once.classList.contains('is-chosen')).toBe(false);
      expect(once.disabled).toBe(false);
      expect(box.querySelector('.task-ask-status').textContent).toBe('没送到，再试一次吧。');
      expect(box.querySelector('.task-ask-status').dataset.tone).toBe('danger');
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('says on the row of the task that a sentence added to an answer was not taken, after the question is gone', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ success: true, note_taken: false }) })));
    try {
      const waiting = task('c1', { status: 'waiting_user', question: permission() });
      show([waiting]);
      card('c1').querySelector('[data-choice="deny"]').click();
      // The task goes on at once, and its question is taken off before the answer is back.
      show([task('c1', { status: 'running', question: null })]);
      await vi.advanceTimersByTimeAsync(0);
      expect(card('c1').querySelector('.task-ask')).toBeNull();
      expect(notice('c1')?.textContent).toBe('回答送到了，补的那句没送到。');
      // Told again as it stands: still said. Not for good.
      show([task('c1', { status: 'running', question: null, progress: 0.4 })]);
      expect(notice('c1')).toBeTruthy();
      await vi.advanceTimersByTimeAsync(15000);
      expect(notice('c1')).toBeNull();
      show([task('c1', { status: 'running', question: null, progress: 0.6 })]);
      expect(notice('c1')).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('still puts the rows in their order when that changed', () => {
    show([task('p1', { type: 'user_plugin' }), task('c2')]);
    expect(order()).toEqual(['c2', 'p1']);
    show([task('p1', { type: 'user_plugin' }), task('c2'), task('c3')]);
    expect(order()).toEqual(['c2', 'c3', 'p1']);
    // The same rows, told in another order: put so, though none came or went.
    show([task('c3'), task('c2'), task('p1', { type: 'user_plugin' })]);
    expect(order()).toEqual(['c3', 'c2', 'p1']);
    // What matters most is nearest the sill: waiting for you, then what failed or is stuck, then at work, done, queued.
    show([task('q1', { status: 'queued' }), task('d1', { status: 'completed' }), task('c3'), task('f1', { status: 'failed' }), task('w1', { status: 'waiting_user', question: permission('qw') })]);
    expect(order()).toEqual(['w1', 'f1', 'c3', 'd1', 'q1']);
    show([task('c3')]);
    expect(order()).toEqual(['c3']);
  });

  it('shows the next question in place of the last with its buttons held back, and none once the task is at work', () => {
    vi.useFakeTimers();
    show([task('c1', { status: 'waiting_user', question: permission() })]);
    expect(card('c1').querySelector('[data-choice="once"]').disabled).toBe(false);
    show([task('c1', { status: 'waiting_user', question: permission('q2', 'rm -rf dist') })]);
    expect(document.querySelectorAll('#agent-task-list .task-ask').length).toBe(1);
    expect(card('c1').querySelector('.task-ask').dataset.questionId).toBe('q2');
    expect(card('c1').querySelector('.task-ask-line')?.textContent).toBe('run the command rm -rf dist');
    // A press on its way to the last question does not approve this one.
    expect(card('c1').querySelector('[data-choice="once"]').disabled).toBe(true);
    vi.advanceTimersByTime(window.NekoPowerAsk.SETTLE_MS);
    expect(card('c1').querySelector('[data-choice="once"]').disabled).toBe(false);
    show([task('c1', { status: 'running', question: null })]);
    expect(card('c1').querySelector('.task-ask')).toBeNull();
    // At work for a moment, shown so, and then the next question: held back all the same.
    show([task('c1', { status: 'waiting_user', question: permission('q3', 'git push') })]);
    expect(card('c1').querySelector('[data-choice="once"]').disabled).toBe(true);
    vi.advanceTimersByTime(window.NekoPowerAsk.SETTLE_MS);
    expect(card('c1').querySelector('[data-choice="once"]').disabled).toBe(false);
    // The same question told again after that: not held back anew.
    show([task('c1', { status: 'running', question: null })]);
    show([task('c1', { status: 'waiting_user', question: permission('q3', 'git push') })]);
    expect(card('c1').querySelector('[data-choice="once"]').disabled).toBe(false);
  });

  it('does not bring back a task stopped from its row when word of it sent before the stop comes after it', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ success: true }) })));
    try {
      window._agentTaskMap = new Map([['c1', task('c1')]]);
      show([task('c1')]);
      expect(await hud._stopHudTask({ id: 'c1', status: 'running' })).toBe(true);
      expect(window._agentTaskMap.has('c1')).toBe(false);
      // Its progress, sent before the stop and coming a moment after the reply to it: not drawn again.
      onTaskUpdate({ id: 'c1', status: 'running' });
      expect(window._agentTaskMap.has('c1')).toBe(false);
      // Nor by a snapshot of the tasks under way sent before the stop.
      taskHelpers().mergeActiveTasksSnapshot([task('c1')], 'Lan');
      expect(window._agentTaskMap.has('c1')).toBe(false);
      // The backend's push that it was cancelled, after that: not drawn again either.
      onTaskUpdate({ id: 'c1', status: 'cancelled' });
      expect(window._agentTaskMap.has('c1')).toBe(false);
      // At work again a while after the stop (taken up again, not an end): shown as any other.
      vi.setSystemTime(Date.now() + 6000);
      onTaskUpdate({ id: 'c1', status: 'running' });
      expect(window._agentTaskMap.has('c1')).toBe(true);
    } finally {
      vi.unstubAllGlobals();
      (window._agentTaskRemoveTimers || new Map()).forEach(timer => clearTimeout(timer));
      delete window._agentDismissedTaskIds;
    }
  });

  it('holds back the buttons of the next question all the same when it was told twice while an answer was on its way', async () => {
    // While an answer is on its way the HUD keeps what it is told and draws only the last of it: the second word
    // of the same new question must not be taken for "nothing new".
    let release;
    const held = new Promise(done => { release = done; });
    vi.stubGlobal('fetch', vi.fn(async () => { await held; return { ok: true, status: 200, json: async () => ({ success: true, note_taken: true }) }; }));
    try {
      show([task('c1', { status: 'waiting_user', question: permission() })]);
      card('c1').querySelector('[data-choice="once"]').click();
      show([task('c1', { status: 'waiting_user', question: permission('q2', 'rm -rf dist') })]);
      show([task('c1', { status: 'waiting_user', question: permission('q2', 'rm -rf dist') })]);
      release();
      for (let i = 0; i < 8; i++) await new Promise(done => setTimeout(done, 0));
      expect(card('c1').querySelector('.task-ask').dataset.questionId).toBe('q2');
      expect(card('c1').querySelector('[data-choice="once"]').disabled).toBe(true);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

// A task agent's own task agents are not shown as tasks: what they ask comes with the task shown
// above them (`sub_questions`, the one that asked first first), hung under its row, drawn in a little.
describe('what the task agents a task agent started ask', () => {
  const below = (id, question, over = {}) => ({ id, name: `agent-${id}`, title: `job ${id}`, question, ...over });
  const asking = (id, subs, over = {}) => task(id, { sub_questions: subs, ...over });
  const block = id => card(id)?.querySelector('.nkh-subs');
  const row = (id, sub) => block(id)?.querySelector(`.nkh-sub[data-mk="sub:${id}/${sub}"]`);
  const subs = id => [...(block(id)?.querySelectorAll('.nkh-sub') || [])].map(node => node.dataset.mk.split('/').pop());
  // The open one has the question under it, in a card right after its line.
  const opened = (id, sub) => {
    const line = row(id, sub);
    if (!line || line.dataset.open !== 'true') return null;
    const next = line.nextElementSibling;
    return next && next.classList.contains('nkh-ask') ? next.querySelector('.task-ask') : null;
  };
  const head = (id, sub) => row(id, sub);

  it('hangs what one asks under the row of the task while it waits', () => {
    show([asking('c1', [below('c2', permission('q2'))]), task('c5')]);
    // The row goes on saying the task is at work; what is asked is right under it.
    expect(card('c1').querySelector('.nkh-row').dataset.status).toBe('running');
    expect(order()).toEqual(['c1', 'c5']);
    // Who asks, and what, with the ways to answer.
    expect(row('c1', 'c2').querySelector('.nkh-sub__text').textContent).toBe('agent-c2 · job c2');
    expect(opened('c1', 'c2').querySelector('.task-ask-line').textContent).toBe('run the command npm test');
    expect(opened('c1', 'c2').querySelector('[data-choice="once"]').disabled).toBe(false);
    expect(block('c5')).toBeNull();

    // Answered (it asks no more): taken away. And with the task, once that is gone.
    show([asking('c1', []), task('c5')]);
    expect(block('c1')).toBeNull();
    show([asking('c1', [below('c2', permission('q2'))]), task('c5')]);
    show([task('c5')]);
    expect(document.querySelectorAll('.nkh-subs').length).toBe(0);
    // Nothing a row can show is not drawn.
    show([asking('c1', [below('c3', null), { name: 'x' }, null])]);
    expect(block('c1')).toBeNull();
    // Hung under a task under way only: one that ended stops the ones it started, which may not be told yet.
    show([asking('c1', [below('c2', permission('q2'))], { status: 'waiting_user', question: permission('q1') })]);
    expect(row('c1', 'c2')).toBeTruthy();
    show([asking('c1', [below('c2', permission('q2'))], { status: 'cancelled' })]);
    expect(block('c1')).toBeNull();
  });

  it('draws what they ask anew in the language the page is turned to, the one opened still open', () => {
    show([asking('c1', [below('c2', permission('q2')), below('c3', permission('q3'))])]);
    head('c1', 'c3').click();
    const words = { 'agent.taskHud.panelTitle': 'NekoPower', 'agent.ask.once': 'Just once' };
    window.t = key => words[key] || key;
    try {
      hud.refreshHudI18n();
      expect(opened('c1', 'c3').querySelector('[data-choice="once"]').textContent).toBe('Just once');
      expect(document.querySelector('.nkh-head__title').textContent).toBe('NekoPower');
      expect(opened('c1', 'c2')).toBeNull();
      // Drawn anew for the language, not put in the place of another: not held back.
      expect(opened('c1', 'c3').querySelector('[data-choice="once"]').disabled).toBe(false);
      expect(document.querySelectorAll('.nkh-subs').length).toBe(1);
    } finally {
      delete window.t;
    }
  });

  it('lets go of what was asked under a task once its row is gone', () => {
    vi.useFakeTimers();
    show([asking('c1', [below('c2', permission('q2'))])]);
    show([task('c9')]);
    // The same one under it asks something else once the task is shown again: the first there, not held back.
    show([asking('c1', [below('c2', permission('q3'))])]);
    expect(opened('c1', 'c2').querySelector('[data-choice="once"]').disabled).toBe(false);
  });

  it('sends the answer to the task agent that asked, against its question', async () => {
    const sent = [];
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      sent.push([url, JSON.parse(init.body)]);
      return { ok: true, status: 200, json: async () => ({ success: true, note_taken: true }) };
    }));
    try {
      show([asking('c1', [below('c2', permission('q2'))])]);
      opened('c1', 'c2').querySelector('[data-choice="once"]').click();
      await new Promise(resolve => setTimeout(resolve, 0));
      expect(sent).toEqual([['/api/agent/commissions/c2/answer', { question_id: 'q2', choice: 'once' }]]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('says on the row of the task that a sentence added to the answer was not taken', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ success: true, note_taken: false }) })));
    try {
      show([asking('c1', [below('c2', permission('q2'))])]);
      opened('c1', 'c2').querySelector('[data-choice="deny"]').click();
      // It goes on at once, and what it asked is taken away before the answer is back.
      show([asking('c1', [])]);
      await vi.advanceTimersByTimeAsync(0);
      expect(notice('c1')?.textContent).toBe('回答送到了，补的那句没送到。');
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('opens the one that asked first and folds the others into a line each, opened by a press', () => {
    show([asking('c1', [below('c2', wordsAsk('q2')), below('c3', permission('q3', 'git push')), below('c4', permission('q4'))])]);
    expect(subs('c1')).toEqual(['c2', 'c3', 'c4']);
    expect(opened('c1', 'c2')).toBeTruthy();
    // The others are a line each, nothing drawn under them until they are opened.
    expect(opened('c1', 'c3')).toBeNull();
    expect(opened('c1', 'c4')).toBeNull();
    expect([head('c1', 'c2'), head('c1', 'c3')].map(node => node.getAttribute('aria-expanded'))).toEqual(['true', 'false']);

    const typed = opened('c1', 'c2').querySelector('.task-ask-input');
    typed.value = 'half a sen';
    head('c1', 'c3').click();
    expect(opened('c1', 'c2')).toBeNull();
    expect(opened('c1', 'c3').querySelector('.task-ask-line').textContent).toBe('run the command git push');
    // Opened by a press on its line, not put in the place of another under the pointer: not held back.
    expect(opened('c1', 'c3').querySelector('[data-choice="once"]').disabled).toBe(false);
    // Told again as it stands: the one opened stays open.
    show([asking('c1', [below('c2', wordsAsk('q2')), below('c3', permission('q3', 'git push')), below('c4', permission('q4'))], { progress: 0.3 })]);
    expect(opened('c1', 'c3')).toBeTruthy();
    expect(document.querySelectorAll('#agent-task-list .nkh-subs .task-ask').length).toBe(1);
    // Folded, not drawn anew: what was typed is still there.
    head('c1', 'c2').click();
    expect(opened('c1', 'c2').querySelector('.task-ask-input')).toBe(typed);
    expect(typed.value).toBe('half a sen');
  });

  it('takes what they ask from the server when the word of it was missed, the task above unchanged', async () => {
    vi.useFakeTimers();
    const schedule = new Function(`${reconcileSource}
 return scheduleAgentTaskReconciliation;`)();
    const told = vi.fn();
    const hudUpdate = window.AgentHUD.updateAgentTaskHUD;
    window.AgentHUD.updateAgentTaskHUD = told;
    window._agentTaskMap = new Map([
      ['c1', asking('c1', [])],
      ['c2', asking('c2', [below('c3', permission('q3'))])],
      ['c5', asking('c5', [below('c6', permission('q6'))])],
    ]);
    // The connection was away: under c1 one asks now, under c2 it asks no more, under c5 it asks the next thing.
    const server = [
      asking('c1', [below('c4', permission('q4'))]),
      asking('c2', []),
      asking('c5', [below('c6', permission('q7'))]),
    ];
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ tasks: server }) })));
    try {
      schedule();
      await vi.advanceTimersByTimeAsync(60000);
      const now = id => window._agentTaskMap.get(id).sub_questions.map(item => `${item.id}:${item.question.id}`);
      expect([now('c1'), now('c2'), now('c5')]).toEqual([['c4:q4'], [], ['c6:q7']]);
      expect(told).toHaveBeenCalled();
      // Nothing changed since: the HUD is not told again.
      told.mockClear();
      await vi.advanceTimersByTimeAsync(60000);
      expect(told).not.toHaveBeenCalled();
    } finally {
      window._agentTaskMap = new Map();
      await vi.advanceTimersByTimeAsync(60000);
      window.AgentHUD.updateAgentTaskHUD = hudUpdate;
      vi.unstubAllGlobals();
    }
  });

  it('says who asks by its name, and by what it does where that says more', () => {
    show([asking('c1', [below('c2', permission('q2'), { title: 'agent-c2' }), below('c3', permission('q3'), { title: '', name: '' })])]);
    expect(row('c1', 'c2').querySelector('.nkh-sub__text').textContent).toBe('agent-c2');
    expect(row('c1', 'c3').querySelector('.nkh-sub__text').textContent).toBe('使魔');
  });

  it('puts the next one up with its buttons held back once the one open is answered', async () => {
    vi.useFakeTimers();
    const two = [below('c2', permission('q2')), below('c3', permission('q3', 'git push'))];
    show([asking('c1', two)]);
    show([asking('c1', two.slice(1))]);
    // In the place of the one answered, under the pointer: a press on its way there does not approve this.
    expect(opened('c1', 'c3').querySelector('[data-choice="once"]').disabled).toBe(true);
    vi.advanceTimersByTime(window.NekoPowerAsk.SETTLE_MS);
    expect(opened('c1', 'c3').querySelector('[data-choice="once"]').disabled).toBe(false);

    // Answered, none asking for a moment, and then another one: put up in the same place all the same.
    show([asking('c1', [])]);
    show([asking('c1', [below('c7', permission('q7'))])]);
    expect(opened('c1', 'c7').querySelector('[data-choice="once"]').disabled).toBe(true);
    vi.advanceTimersByTime(window.NekoPowerAsk.SETTLE_MS);
    // Once the task's row was gone, one that asks under it later is the first there again: not held back.
    show([task('c9')]);
    show([asking('c1', [below('c8', permission('q8'))])]);
    expect(opened('c1', 'c8').querySelector('[data-choice="once"]').disabled).toBe(false);

    // Drawn while it was open before, folded since, with words typed in it: shown as it was, held back the same,
    // from the keyboard as well (a button reached by Tab, Enter in the line).
    const sent = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ success: true, note_taken: true }) }));
    vi.stubGlobal('fetch', sent);
    try {
      const three = [below('c4', permission('q4')), below('c5', { kind: 'report', id: 'q5', question: 'Use the newest?' }), below('c6', permission('q6'))];
      show([asking('c1', three)]);
      head('c1', 'c5').click();
      opened('c1', 'c5').querySelector('.task-ask-input').value = 'half a sen';
      head('c1', 'c4').click();
      show([asking('c1', three.slice(1))]);
      const box = opened('c1', 'c5');
      const input = box.querySelector('.task-ask-input');
      expect(input.value).toBe('half a sen');
      expect(box.querySelector('[data-ask-send]').disabled).toBe(true);
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      await vi.advanceTimersByTimeAsync(0);
      expect(sent).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(window.NekoPowerAsk.SETTLE_MS);
      expect(box.querySelector('[data-ask-send]').disabled).toBe(false);
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      await vi.advanceTimersByTimeAsync(0);
      expect(sent.mock.calls.map(call => call[0])).toEqual(['/api/agent/commissions/c5/answer']);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('shows what one asks anew in place of what it asked with the buttons held back', () => {
    vi.useFakeTimers();
    show([asking('c1', [below('c2', permission('q2'))])]);
    show([asking('c1', [below('c2', permission('q7', 'rm -rf dist'))])]);
    expect(block('c1').querySelectorAll('.task-ask').length).toBe(1);
    expect(opened('c1', 'c2').querySelector('.task-ask-line').textContent).toBe('run the command rm -rf dist');
    expect(opened('c1', 'c2').querySelector('[data-choice="once"]').disabled).toBe(true);
    vi.advanceTimersByTime(window.NekoPowerAsk.SETTLE_MS);
    // Back at work for a moment, and asking the next thing: held back all the same.
    show([asking('c1', [])]);
    show([asking('c1', [below('c2', permission('q8', 'git push'))])]);
    expect(opened('c1', 'c2').querySelector('[data-choice="once"]').disabled).toBe(true);
  });

  it('leaves the line being typed into alone while the tasks are updated', () => {
    const two = [below('c2', wordsAsk('q2')), below('c3', permission('q3'))];
    show([asking('c1', two), task('c5')]);
    const input = opened('c1', 'c2').querySelector('.task-ask-input');
    input.focus();
    input.value = 'use pn';
    show([asking('c1', two, { progress: 0.5 }), task('c5', { progress: 0.4 })]);
    show([task('c6'), asking('c1', two, { progress: 0.6 }), task('c5', { progress: 0.4 })]);
    expect(opened('c1', 'c2').querySelector('.task-ask-input')).toBe(input);
    expect(document.activeElement).toBe(input);
    expect(input.value).toBe('use pn');
  });

  it('is not a press on the row (no detail opened) when its line is pressed', () => {
    const opens = vi.fn();
    hud.openPowerWindow = opens;
    show([asking('c1', [below('c2', permission('q2')), below('c3', permission('q3'))])]);
    head('c1', 'c3').click();
    expect(opens).not.toHaveBeenCalled();
    // The row itself does open it.
    card('c1').querySelector('.nkh-row').click();
    expect(opens).toHaveBeenCalledTimes(1);
    expect(opens.mock.calls[0][0].commission).toBe('c1');
  });

  it('routes disruptive/persona/warned self-settings to heavy HUD tier (no quick-approve), expands light diffs by default, suppresses detail 404, and strips always', () => {
    const words = {
      'agent.ask.settings.settingKeys.character.persona_preset': 'Persona preset',
      'agent.ask.settings.settingKeys.proactive.mode': 'Proactive mode',
      'agent.ask.settings.uiLocations.character_editor': 'Character Card Manager',
      'agent.ask.settings.conflicts.custom_prompt_conflicts_with_preset': 'Conflicts with custom prompt in {{location}}',
      'agent.ask.settings.before': 'Before',
      'agent.ask.settings.after': 'After',
    };
    window.t = key => words[key] || key;
    try {
      // 1. Persona / clears_recent_history / restarts_session / conflict_warnings MUST classify as 'heavy'
      //    in HUD: no one-click approve ('once'), only open-chat + deny (and zero CommissionDetail 404 link).
      const setting = (over) => ({ setting_key: 'character.voice_id', risk: 'medium', restarts_session: false, clears_recent_history: false, conflict_warnings: [], diffs: [{ field: 'character.voice_id', before: 'v1', after: 'v2' }], ...over });
      const heavyCases = [
        { id: 'self-settings:Lan:persona', question: { kind: 'permission', id: 'q-hud-persona', category: 'self_persona', options: ['always', 'once', 'deny'], question: 'Switch persona preset?',
          detail: { setting_change: setting({ setting_key: 'character.persona_preset', risk: 'persona', restarts_session: true, clears_recent_history: true, conflict_warnings: [{ code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' }], diffs: [{ field: 'character.persona_preset', before: 'default\nline2', after: 'tsundere\nline2' }] }) } } },
        { id: 'self-settings:Lan:restart', question: { kind: 'permission', id: 'q-hud-restart', category: 'self_setting', options: ['once', 'deny'], line: 'Change voice?', detail: { setting_change: setting({ restarts_session: true }) } } },
        { id: 'self-settings:Lan:history', question: { kind: 'permission', id: 'q-hud-history', category: 'self_setting', options: ['once', 'deny'], line: 'Change language?',
          detail: { setting_change: setting({ setting_key: 'character.language_preference', clears_recent_history: true, diffs: [{ field: 'character.language_preference', before: 'zh', after: 'en' }] }) } } },
        { id: 'self-settings:Lan:conflict', question: { kind: 'permission', id: 'q-hud-conflict', category: 'self_setting', options: ['once', 'deny'], line: 'Enable vision?',
          detail: { setting_change: setting({ setting_key: 'proactive.vision_enabled', conflict_warnings: [{ code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' }], diffs: [{ field: 'proactive.vision_enabled', before: false, after: true }] }) } } },
      ];
      for (const item of heavyCases) {
        expect(window.NekoPowerAsk.buildDetailRef({ taskId: item.id }, window.NekoPowerAsk.view(item.question))).toBeNull();
        show([task(item.id, { status: 'waiting_user', question: item.question })]);
        const c = card(item.id);
        expect(c.querySelector('.task-ask')?.dataset.tier, item.id).toBe('heavy');
        expect([...c.querySelectorAll('[data-choice]')].map(n => n.dataset.choice), item.id).toEqual(['deny']);
        expect(c.querySelector('[data-ask-action="focus-chat"]'), item.id).toBeTruthy();
        expect(c.querySelector('[data-ask-action="open-detail"]'), item.id).toBeNull();
      }

      // 2. Clean non-disruptive setting classifies as 'light' with ['once', 'deny'],
      //    and even a long diff is expanded by default whenever an approve button is shown!
      const cleanLongSetting = {
        kind: 'permission', id: 'q-setting-hud-light', category: 'self_setting', options: [], choices: ['always', 'once', 'deny'], line: 'Update proactive mode?',
        detail: { setting_change: setting({ setting_key: 'proactive.mode', diffs: [{ field: 'proactive.mode', before: 'x'.repeat(100) + '\nline2', after: 'y'.repeat(100) + '\nline2' }] }) },
      };
      show([task('self-settings:Lan:light', { status: 'waiting_user', question: cleanLongSetting })]);
      const cLight = card('self-settings:Lan:light');
      expect(cLight.querySelector('.task-ask')?.dataset.tier).toBe('light');
      // Light-tier structured setting cards omit the duplicate raw .task-ask-line above .task-ask-setting.
      expect(cLight.querySelector('.task-ask-line')).toBeNull();
      expect(cLight.querySelector('.task-ask-setting-key')?.textContent).toBe('Proactive mode');
      expect([...cLight.querySelectorAll('[data-choice]')].map(n => n.dataset.choice)).toEqual(['once', 'deny']);
      expect(cLight.querySelector('[data-ask-action="open-detail"]')).toBeNull();
      const diffsBox = cLight.querySelector('[data-ask-setting-diffs]');
      expect(diffsBox.hidden).toBe(false);
      expect(diffsBox.textContent).toContain('x'.repeat(100) + '\nline2');
      cLight.querySelector('[data-ask-setting-diff="toggle"]').click();
      expect(diffsBox.hidden).toBe(true);
      cLight.querySelector('[data-ask-setting-diff="toggle"]').click();
      expect(diffsBox.hidden).toBe(false);

      // 2b. Heavy-tier HUD and NekoPowerAsk.view build concise summary from UI locale (never raw backend line).
      window.t = (key, arg) => {
        const table = {
          'agent.ask.settings.settingKeys.autoMemoryRecallEnabled': '记忆自动召回',
          'agent.ask.settings.settingKeys.character.persona_preset': '人设预设',
          'agent.ask.settings.valueOn': '开启',
          'agent.ask.settings.valueOff': '关闭',
          'agent.ask.settings.defaultValue': '默认',
          'memory.characterSelection.frail_younger_sister.name': '病弱妹妹',
        };
        if (Object.prototype.hasOwnProperty.call(table, key)) return table[key];
        return typeof arg === 'string' ? arg : (arg && typeof arg.defaultValue === 'string' ? arg.defaultValue : key);
      };
      const heavyPresetQuestion = {
        kind: 'permission', id: 'q-hud-locale-summary', category: 'self_persona', options: ['once', 'deny'],
        line: 'Change character.persona_preset: default -> frail_younger_sister',
        detail: { setting_change: setting({ setting_key: 'character.persona_preset', risk: 'persona', target_name: 'Lan', restarts_session: true, clears_recent_history: true, diffs: [{ field: 'character.persona_preset', before: null, after: 'frail_younger_sister' }] }) },
      };
      show([task('self-settings:Lan:heavy-locale', { status: 'waiting_user', question: heavyPresetQuestion })]);
      const cHeavyLoc = card('self-settings:Lan:heavy-locale');
      expect(cHeavyLoc.querySelector('.task-ask')?.dataset.tier).toBe('heavy');
      expect(cHeavyLoc.querySelector('.task-ask-line')?.textContent).toBe('人设预设 · Lan: 默认 → 病弱妹妹');
      expect(cHeavyLoc.querySelector('.task-ask-line')?.textContent).not.toContain('Change character.persona_preset');

      const lightBoolQuestion = {
        kind: 'permission', id: 'q-hud-bool-locale', category: 'self_setting', options: ['once', 'deny'], line: 'Change autoMemoryRecallEnabled: on -> off',
        detail: { setting_change: setting({ setting_key: 'autoMemoryRecallEnabled', diffs: [{ field: 'autoMemoryRecallEnabled', before: true, after: false }] }) },
      };
      show([task('self-settings:Lan:light-bool', { status: 'waiting_user', question: lightBoolQuestion })]);
      const cLightBool = card('self-settings:Lan:light-bool');
      expect(cLightBool.querySelector('.task-ask-line')).toBeNull();
      expect(cLightBool.querySelector('[data-setting-diff-before]')?.textContent).toContain('开启');
      expect(cLightBool.querySelector('[data-setting-diff-after]')?.textContent).toContain('关闭');

      // 3. Non-self-setting permission card keeps command/whole precedence over questionText,
      //    and empty options array falls back to choices.
      const cmdView = window.NekoPowerAsk.view({
        kind: 'permission', id: 'q-cmd-prec', options: [], choices: ['once', 'deny'], question: 'Friendly description', detail: { command: 'pytest -q' },
      });
      expect(cmdView.line).toBe('pytest -q');
      expect(cmdView.options).toEqual(['once', 'deny']);
    } finally {
      delete window.t;
    }
  });

  it('passes interpolation vars, default conflict locations, and missing-location fallback through real i18next-like safeT/t', () => {
    const words = {
      'agent.ask.settings.uiLocations.privacy': 'Privacy Settings',
      'agent.ask.settings.uiLocations.character_editor': 'Character Card Manager',
      'agent.ask.settings.conflicts.privacy_mode_blocks_vision': 'Privacy mode is active; change it manually in {{location}}.',
      'agent.ask.settings.conflicts.custom_prompt_conflicts_with_preset': 'Conflicts with custom prompt in {{location}}.',
      'agent.ask.settings.conflicts.proactive_main_switch_off': 'Proactive Chat is currently turned off.',
      'agent.ask.settings.conflicts.custom_loc_only': 'Change it manually in {{location}}.',
    };
    // Mimics real i18next.t(key, arg): replaces every {{var}} using arg[var] ?? '' BEFORE returning.
    const i18nextLikeT = (key, arg) => {
      const params = arg && typeof arg === 'object' ? arg : null;
      const fallback = typeof arg === 'string' ? arg : (params && typeof params.defaultValue === 'string' ? params.defaultValue : key);
      const template = Object.prototype.hasOwnProperty.call(words, key) ? words[key] : fallback;
      return String(template).replace(/\{\{(\w+)\}\}/g, (_, name) =>
        params && Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : '');
    };
    window.t = i18nextLikeT;
    window.safeT = (key, arg) => i18nextLikeT(key, arg);
    try {
      const cases = [
        { id: 'self-settings:Lan:i18next-default-loc', warning: { code: 'privacy_mode_blocks_vision' }, expected: 'Privacy mode is active; change it manually in Privacy Settings.' },
        { id: 'self-settings:Lan:i18next-explicit-loc', warning: { code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' }, expected: 'Conflicts with custom prompt in Character Card Manager.' },
        { id: 'self-settings:Lan:i18next-main-switch', warning: { code: 'proactive_main_switch_off' }, expected: 'Proactive Chat is currently turned off.' },
        { id: 'self-settings:Lan:i18next-missing-loc', warning: { code: 'custom_loc_only', message: 'Voice session is currently starting.' }, expected: 'Voice session is currently starting.' },
      ];
      for (const item of cases) {
        show([task(item.id, {
          status: 'waiting_user',
          question: {
            kind: 'permission', id: `q-${item.id}`, category: 'self_setting', options: ['once', 'deny'], line: 'Enable setting?',
            detail: { setting_change: { setting_key: 'proactive.vision_enabled', risk: 'medium', conflict_warnings: [item.warning], diffs: [{ field: 'proactive.vision_enabled', before: false, after: true }] } },
          },
        })]);
        const c = card(item.id);
        expect(c.querySelector('.task-ask')?.dataset.tier).toBe('heavy');
        expect(c.querySelector(`[data-setting-warning="${item.warning.code}"]`)?.textContent).toBe(item.expected);
      }
    } finally {
      delete window.safeT;
      delete window.t;
    }
  });

  it('falls back to /api/agent/questions?local_only=1 on HTTP 502 and preserves existing task rows while surfacing local self-settings cards', async () => {
    const existingTask = task('c-running', { status: 'waiting_user', question: permission('q-running') });
    show([existingTask]);
    const localCard = {
      task_id: 'self-settings:Lan:q-502', title: 'Change setting',
      question: { kind: 'permission', id: 'q-502', category: 'self_setting', options: ['once', 'deny'], line: 'Update proactive mode?',
        detail: { setting_change: { setting_key: 'proactive.mode', risk: 'medium', restarts_session: false, clears_recent_history: false, conflict_warnings: [], diffs: [{ field: 'proactive.mode', before: 'chat', after: 'silent' }] } } },
    };
    const seenUrls = [];
    const seenSignals = [];
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      seenUrls.push(String(url));
      seenSignals.push(init && init.signal);
      if (String(url) === '/api/agent/questions') return { ok: false, status: 502, json: async () => ({ detail: 'agent_unreachable' }) };
      if (String(url) === '/api/agent/questions?local_only=1') return { ok: true, status: 200, json: async () => ({ questions: [localCard], agent_unreadable: true }) };
      return { ok: false, status: 404, json: async () => ({}) };
    }));
    const appended = [];
    const updated = [];
    window.reactChatWindowHost = {
      appendMessage: (msg) => appended.push(msg),
      updateMessage: (id, patch) => updated.push({ id, patch }),
      getState: () => ({ messages: appended }),
    };
    try {
      // Seed an existing agent task ask card before sync so we prove 502 fallback does not close it.
      window.NekoPowerAsk.receive({ task_id: 'c-running', title: 'Running task', question: permission('q-running') });
      expect(appended.some(m => m.blocks?.[0]?.taskId === 'c-running')).toBe(true);
      updated.length = 0;

      await window.NekoPowerAsk.sync();
      expect(seenUrls).toEqual(['/api/agent/questions', '/api/agent/questions?local_only=1']);
      expect(seenSignals[0]).toBeTruthy();
      expect(seenSignals[1]).toBe(seenSignals[0]);
      // Local self-settings card was surfaced to the chat window host.
      expect(appended.some(m => m.blocks?.[0]?.taskId === 'self-settings:Lan:q-502' && m.blocks?.[0]?.state === 'pending')).toBe(true);
      // Existing agent task card was NOT closed or wiped even though agent_server returned 502.
      expect(updated.some(u => u.patch?.blocks?.[0]?.taskId === 'c-running' && u.patch?.blocks?.[0]?.state === 'closed')).toBe(false);
      expect(card('c-running')).toBeTruthy();
      expect(card('c-running').querySelector('[data-question-id="q-running"]')).toBeTruthy();
    } finally {
      delete window.reactChatWindowHost;
    }
  });

  it('renders task.ui_notice in active UI language ahead of English outcome_brief and re-translates on refreshHudI18n', () => {
    const zhWords = {
      'agent.taskHud.panelTitle': '喵能力',
      'agent.hudNotice.taskFailed.hostRestart': '喵能力中途重启了，这件事没有办完。',
      'agent.hudNotice.usageLimitStopped': '已达单件用量上限（已用 {{used}} token），任务已停止。',
    };
    const jaWords = {
      'agent.taskHud.panelTitle': 'にゃんパワー',
      'agent.hudNotice.taskFailed.hostRestart': 'NekoPower が途中で再起動したため完了できませんでした。',
      'agent.hudNotice.usageLimitStopped': '1件あたりの上限（{{used}} トークン使用）に達したため停止しました。',
    };
    let activeDict = zhWords;
    window.t = (key) => (Object.prototype.hasOwnProperty.call(activeDict, key) ? activeDict[key] : key);
    const third = id => card(id).querySelector('.nkh-l3 span')?.textContent;
    try {
      const restartTask = task('c-restart', {
        status: 'failed',
        outcome_brief: 'NekoPower restarted in the middle of this, so it was not finished.',
        ui_notice: { parts: [{ key: 'agent.hudNotice.taskFailed.hostRestart', fallback: 'NekoPower restarted in the middle of this, so it was not finished.' }] },
      });
      const usageTask = task('c-usage', {
        status: 'blocked',
        outcome_brief: 'This task reached the usage limit set for one task (3k tokens used).',
        ui_notice: { parts: [{ key: 'agent.hudNotice.usageLimitStopped', params: { used: '3k' }, fallback: 'This task reached the usage limit set for one task (3k tokens used).' }] },
      });

      show([restartTask, usageTask]);
      expect(third('c-restart')).toBe('喵能力中途重启了，这件事没有办完。');
      expect(third('c-usage')).toBe('已达单件用量上限（已用 3k token），任务已停止。');

      // Switch UI language to Japanese and refresh HUD i18n -> re-translates from structured ui_notice.
      activeDict = jaWords;
      hud.refreshHudI18n();
      expect(third('c-restart')).toBe('NekoPower が途中で再起動したため完了できませんでした。');
      expect(third('c-usage')).toBe('1件あたりの上限（3k トークン使用）に達したため停止しました。');
      expect(document.querySelector('.nkh-head__title').textContent).toBe('にゃんパワー');

      // Unknown key smoothly falls back to part.fallback / outcome_brief.
      activeDict = { 'agent.taskHud.panelTitle': 'NekoPower' };
      hud.refreshHudI18n();
      expect(third('c-restart')).toBe('NekoPower restarted in the middle of this, so it was not finished.');
    } finally {
      delete window.t;
    }
  });

  it('keeps HUD compact rows concise for worktree ui_notice with prefix_text/has_prefix and interpolates single-pass', () => {
    const dict: Record<string, string> = {
      'agent.taskHud.panelTitle': '喵能力',
      'agent.hudNotice.treeLanded.files': '已将 {{count}} 个文件落地到工作目录。',
      'agent.hudNotice.treeNotLanded.conflicts': '改动未能落地（冲突：{{detail}}，涉及 {{other}}）。',
    };
    window.t = (key) => (Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : key);
    try {
      const landedTask = task('c-tree-done', {
        status: 'completed',
        outcome_brief: '已完成认证逻辑重构',
        ui_notice: {
          prefix_text: '# Full Report Heading\n\nLong markdown body that must not replace outcome_brief',
          joiner: '\n\n',
          parts: [{ key: 'agent.hudNotice.treeLanded.files', params: { count: 3 }, fallback: 'Landed 3 files.' }],
        },
      });
      const blockedTask = task('c-tree-blocked', {
        status: 'blocked',
        outcome_brief: '尝试更新配置但遇到冲突',
        ui_notice: {
          has_prefix: true,
          parts: [{ key: 'agent.hudNotice.treeNotLanded.conflicts', params: { detail: 'literal {other}', other: 'auth.ts' }, fallback: 'Changes were not landed.' }],
        },
      });

      show([landedTask, blockedTask]);
      const landedDesc = card('c-tree-done').querySelector('.nkh-l3 span');
      expect(landedDesc?.textContent).toBe('已完成认证逻辑重构');
      expect(landedDesc?.textContent).not.toContain('# Full Report Heading');
      expect(landedDesc?.getAttribute('title')).toContain('已将 3 个文件落地到工作目录。');

      const blockedDesc = card('c-tree-blocked').querySelector('.nkh-l3 span');
      expect(blockedDesc?.textContent).toBe('改动未能落地（冲突：literal {other}，涉及 auth.ts）。');
    } finally {
      delete window.t;
    }
  });
});

describe('the task HUD around its edges', () => {
  const frame = () => document.getElementById('agent-task-hud');

  it('goes with the last plugin page it was shown for, and stays where the tutorial asked for it', () => {
    hud.createAgentTaskHUD();
    hud.showAgentTaskHUD({ ignoreVisibilityPreference: true, byPluginContent: true });
    hud.pluginMounts().setPresence(true);
    expect(frame().style.display).toBe('flex');
    hud.pluginMounts().setPresence(false);
    expect(frame().style.display).toBe('none');
    // Asked past the switch by the tutorial, with nothing in it: it stays.
    hud.showAgentTaskHUD({ ignoreVisibilityPreference: true });
    expect(frame().style.display).toBe('flex');
    hud.pluginMounts().setPresence(true);
    hud.pluginMounts().setPresence(false);
    expect(frame().style.display).toBe('flex');
  });

  it('sets its drawing up on a frame left without one, at the next update of the tasks', () => {
    const view = window.NekoHudView;
    delete window.NekoHudView;
    show([task('c1')]);
    expect(frame()).not.toBeNull();
    expect(hud._view).toBeFalsy();
    window.NekoHudView = view;
    // Nothing asks for the HUD to be made again: the next update of the tasks does it.
    show([task('c1')]);
    expect(hud._view).toBeTruthy();
    expect(card('c1')).not.toBeNull();
  });

  it('draws the tasks it already knows when its drawing is set up by being shown alone', () => {
    const view = window.NekoHudView;
    delete window.NekoHudView;
    show([task('c1')]);
    expect(hud._view).toBeFalsy();
    window.NekoHudView = view;
    // The switch turned on again: shown, with no update of the tasks to follow.
    hud.showAgentTaskHUD();
    expect(hud._view).toBeTruthy();
    expect(card('c1')).not.toBeNull();
    expect(frame().style.display).toBe('flex');
  });

  it('does not clear away a task from an old row that said it had ended when it is at work again', async () => {
    window._agentTaskMap = new Map([['c1', task('c1')]]);
    show([task('c1')]);
    expect(await hud._stopHudTask({ id: 'c1', status: 'blocked' })).toBe(false);
    expect(window._agentTaskMap.has('c1')).toBe(true);
  });

  it('asks the backend once to stop a task, however often its stop is pressed meanwhile', async () => {
    let release;
    const held = new Promise(done => { release = done; });
    // Only the stop itself gets no reply yet (the page's token is asked for first, and answered).
    const sent = vi.fn(async (url) => {
      if (String(url).includes('/cancel')) await held;
      return { ok: true, status: 200, json: async () => ({ success: true }) };
    });
    vi.stubGlobal('fetch', sent);
    try {
      window._agentTaskMap = new Map([['c1', task('c1')]]);
      show([task('c1')]);
      const first = hud._stopHudTask({ id: 'c1', status: 'running' });
      const again = hud._stopHudTask({ id: 'c1', status: 'running' });
      for (let i = 0; i < 6; i++) await new Promise(done => setTimeout(done, 0));
      expect(sent.mock.calls.filter(([url]) => String(url).includes('/cancel')).length).toBe(1);
      release();
      expect(await first).toBe(true);
      expect(await again).toBe(true);
    } finally {
      vi.unstubAllGlobals();
      delete window._agentDismissedTaskIds;
    }
  });

  it('keeps the keyboard on the cat it was on when the tasks are drawn anew', () => {
    const seatOf = id => [...document.querySelectorAll('.nkm-seat')].find(el => (el.getAttribute('aria-label') || '').includes(`task ${id}`));
    show([task('c1'), task('c2')]);
    seatOf('c2').focus();
    expect(document.activeElement).toBe(seatOf('c2'));
    // A word of progress on each: the row of cats is made anew, and the keyboard stays with the same cat.
    show([task('c1', { doing: 'one step' }), task('c2', { doing: 'another step' })]);
    expect(document.activeElement).toBe(seatOf('c2'));
  });

  it('keeps the keyboard on the cat of the plugins when the first of them is done and another comes first', () => {
    const plugin = (id, status) => task(id, { type: 'user_plugin', status, params: { description: `plugin ${id}`, plugin_id: id, plugin_name: `Plugin ${id}` } });
    const pluginsSeat = () => [...document.querySelectorAll('.nkm-seat')].find(el => !(el.getAttribute('aria-label') || '').includes('task c1'));
    show([task('c1'), plugin('p1', 'running'), plugin('p2', 'running')]);
    pluginsSeat().focus();
    expect(document.activeElement).toBe(pluginsSeat());
    // p1 done: p2 at work comes first in the plugins' cat, which is the same cat all the same.
    show([task('c1'), plugin('p1', 'completed'), plugin('p2', 'running')]);
    expect(document.activeElement).toBe(pluginsSeat());
  });

  it('leaves one drawing in its frame when it sets one up again after a try that broke halfway', () => {
    const view = window.NekoHudView;
    const said = vi.spyOn(console, 'error').mockImplementation(() => {});
    window.NekoHudView = {
      ...view,
      create(host) {
        const half = document.createElement('div');
        half.id = 'agent-task-list';
        host.appendChild(half);
        throw new Error('broke halfway');
      },
    };
    try {
      show([task('c1')]);
      expect(hud._view).toBeFalsy();
      window.NekoHudView = view;
      show([task('c1')]);
      expect(hud._view).toBeTruthy();
      expect(document.querySelectorAll('#agent-task-list').length).toBe(1);
      expect(card('c1')).not.toBeNull();
    } finally {
      window.NekoHudView = view;
      said.mockRestore();
    }
  });

  it('gives up on an answer whose token never comes, and does not send it when the token comes at last', async () => {
    vi.useFakeTimers();
    const urls = [];
    let giveToken;
    window.nekoLocalMutationSecurity = {
      getMutationHeaders: () => new Promise(done => { giveToken = () => done({ 'X-Neko-Token': 'test' }); }),
    };
    vi.stubGlobal('fetch', vi.fn((url, init) => {
      // As a browser does: a request whose signal was cut off already is not sent.
      if (init && init.signal && init.signal.aborted) return Promise.reject(new Error('aborted'));
      urls.push(String(url));
      return Promise.resolve({ ok: true, status: 200, json: async () => ({ questions: [] }) });
    }));
    try {
      show([task('c1', { status: 'waiting_user', question: permission() })]);
      card('c1').querySelector('[data-choice="once"]').click();
      await vi.advanceTimersByTimeAsync(window.NekoPowerAsk.ANSWER_MS + 50);
      // Given up within the time an answer has, and looked into (what waits is read).
      expect(urls.some(url => url.includes('/api/agent/questions'))).toBe(true);
      giveToken();
      await vi.advanceTimersByTimeAsync(1);
      expect(urls.filter(url => url.includes('/c1/answer')).length).toBe(0);
    } finally {
      vi.unstubAllGlobals();
      delete window.nekoLocalMutationSecurity;
    }
  });

  it('names a familiar in full with the same words as in short when a translation is missing', () => {
    window.t = key => key;
    try {
      const familiar = task('c1', { familiar: { preset: 'scout', title: 'links' } });
      const full = hud._familiarName(familiar);
      expect(full).not.toContain('agent.taskHud');
      expect(full).toContain('links');
    } finally {
      delete window.t;
    }
  });

  it('looks into an answer that gets no reply at all, and takes other answers again', async () => {
    vi.useFakeTimers();
    const urls = [];
    vi.stubGlobal('fetch', vi.fn((url, init) => {
      urls.push(String(url));
      if (String(url).includes('/answer')) {
        // No reply, ever, until the page gives up on it.
        return new Promise((_, fail) => { init.signal.addEventListener('abort', () => fail(new Error('aborted'))); });
      }
      return Promise.resolve({ ok: true, status: 200, json: async () => ({ questions: [] }) });
    }));
    try {
      show([task('c1', { status: 'waiting_user', question: permission() }), task('c2', { status: 'waiting_user', question: permission('q2', 'git push') })]);
      card('c1').querySelector('[data-choice="once"]').click();
      await vi.advanceTimersByTimeAsync(1);
      expect(urls.filter(url => url.includes('/c1/answer')).length).toBe(1);
      // Another answer meanwhile is not taken (one at a time).
      card('c2').querySelector('[data-choice="once"]').click();
      await vi.advanceTimersByTimeAsync(1);
      expect(urls.filter(url => url.includes('/c2/answer')).length).toBe(0);
      await vi.advanceTimersByTimeAsync(window.NekoPowerAsk.ANSWER_MS + 50);
      // Looked into (what waits is read), and the HUD takes an answer again.
      expect(urls.some(url => url.includes('/api/agent/questions'))).toBe(true);
      card('c2').querySelector('[data-choice="once"]').click();
      await vi.advanceTimersByTimeAsync(1);
      expect(urls.filter(url => url.includes('/c2/answer')).length).toBe(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
