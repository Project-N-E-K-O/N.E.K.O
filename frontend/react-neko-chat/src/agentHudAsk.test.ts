// @ts-nocheck -- runs the page's own scripts from disk with Node's modules, which this package's types leave out
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The task HUD (static/common-ui-hud.js) with the question of a task that waits for the user
// drawn inside its card (static/app/app-nekopower-ask.js): the two scripts as the page loads them.
const hudSource = readFileSync(resolve(process.cwd(), '../../static/common-ui-hud.js'), 'utf8');
const askSource = readFileSync(resolve(process.cwd(), '../../static/app/app-nekopower-ask.js'), 'utf8');
// The page's own check of the tasks against the server (in `app-websocket.js`), cut out of its file:
// from where its state is declared to the next function after it.
const socketSource = readFileSync(resolve(process.cwd(), '../../static/app/app-websocket.js'), 'utf8');
const reconcileStart = socketSource.indexOf('    let _agentTaskReconcileTimer = null;');
const reconcileEnd = socketSource.indexOf('}, 5000);', reconcileStart);
const reconcileSource = socketSource.slice(reconcileStart, socketSource.indexOf('}', reconcileEnd + 9) + 1);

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
const card = id => document.querySelector(`.task-card[data-task-id="${id}"]`);
const order = () => [...document.querySelectorAll('.task-card')].map(node => node.dataset.taskId);

beforeEach(() => {
  document.body.innerHTML = '<div id="agent-task-hud"><div id="agent-task-list"><div id="agent-task-empty"></div></div></div>';
  delete window.AgentHUD;
  delete window.NekoPowerAsk;
  new Function(askSource)();
  new Function(hudSource)();
  hud = window.AgentHUD;
});
afterEach(() => {
  vi.useRealTimers();
  document.body.innerHTML = '';
});

describe('the task HUD and what a task asks', () => {
  it('draws the question of a task that waits for the user in its card, and of no other', () => {
    show([task('c1', { status: 'waiting_user', question: permission() }), task('c2')]);
    expect(card('c1').querySelector('.task-ask-line')?.textContent).toBe('run the command npm test');
    expect(card('c1').querySelector('.task-ask')?.dataset.tier).toBe('light');
    expect(card('c1').querySelector('[data-choice="once"]')).toBeTruthy();
    expect(card('c1').querySelector('.task-ask-input')).toBeNull();
    expect(card('c2').querySelector('.task-ask')).toBeNull();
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
    const moved = vi.fn();
    new MutationObserver(moved).observe(document.getElementById('agent-task-list'), { childList: true });
    input.focus();
    input.value = 'use pn';
    // Another task moves on; this one is told again as it stands.
    show([{ ...waiting }, task('c2', { progress: 0.5 })]);
    show([{ ...waiting }, task('c2', { progress: 0.9 })]);
    expect(card('c1').querySelector('.task-ask-input')).toBe(input);
    expect(document.activeElement).toBe(input);
    expect(input.value).toBe('use pn');
    // Not taken out and put back: that is what loses the focus, and breaks a word being composed.
    return Promise.resolve().then(() => expect(moved).not.toHaveBeenCalled());
  });

  it('leaves it alone as well when another task comes or goes', async () => {
    const waiting = task('c2', { status: 'waiting_user', question: wordsAsk('q2') });
    show([task('c1'), waiting]);
    const input = card('c2').querySelector('.task-ask-input');
    const asking = card('c2');
    const taken = [];
    new MutationObserver(records => records.forEach(record => taken.push(...record.removedNodes)))
      .observe(document.getElementById('agent-task-list'), { childList: true });
    input.focus();
    input.value = 'use pn';
    // One more task, put after it; then one put before it (a plugin's sinks below the familiars').
    show([task('c1'), { ...waiting }, task('c3')]);
    show([task('c1'), { ...waiting }, task('c3'), task('p9', { type: 'user_plugin' })]);
    show([{ ...waiting }, task('c3'), task('p9', { type: 'user_plugin' })]);
    expect(order()).toEqual(['c2', 'c3', 'p9']);
    expect(card('c2')).toBe(asking);
    expect(document.activeElement).toBe(input);
    await Promise.resolve();
    // The card that is being typed into was never taken out of the list.
    expect(taken.includes(asking)).toBe(false);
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

  it('says on the card of the task that a sentence added to an answer was not taken, after the question is gone', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ success: true, note_taken: false }) })));
    try {
      const waiting = task('c1', { status: 'waiting_user', question: permission() });
      show([waiting]);
      card('c1').querySelector('[data-choice="deny"]').click();
      // The task goes on at once, and its question is taken off the card before the answer is back.
      show([task('c1', { status: 'running', question: null })]);
      await vi.advanceTimersByTimeAsync(0);
      expect(card('c1').querySelector('.task-ask')).toBeNull();
      expect(card('c1').querySelector('.task-ask-notice')?.textContent).toBe('回答送到了，补的那句没送到。');
      // Told again as it stands: still said. Not for good.
      show([task('c1', { status: 'running', question: null, progress: 0.4 })]);
      expect(card('c1').querySelector('.task-ask-notice')).toBeTruthy();
      await vi.advanceTimersByTimeAsync(15000);
      expect(card('c1').querySelector('.task-ask-notice')).toBeNull();
      show([task('c1', { status: 'running', question: null, progress: 0.6 })]);
      expect(card('c1').querySelector('.task-ask-notice')).toBeNull();

      // The task asks its next question before the last answer is back: saying the sentence was
      // lost leaves that question, and what is being typed into it, as they are.
      let back = () => {};
      vi.stubGlobal('fetch', vi.fn(() => new Promise(resolve => {
        back = () => resolve({ ok: true, status: 200, json: async () => ({ success: true, note_taken: false }) });
      })));
      show([task('c2', { status: 'waiting_user', question: permission('q1') })]);
      card('c2').querySelector('[data-choice="deny"]').click();
      await vi.advanceTimersByTimeAsync(0);
      show([task('c2', { status: 'waiting_user', question: wordsAsk('q2', 'Which branch?') })]);
      const next = card('c2').querySelector('.task-ask-input');
      next.value = 'half a sen';
      back();
      await vi.advanceTimersByTimeAsync(0);
      expect(card('c2').querySelector('.task-ask').dataset.questionId).toBe('q2');
      expect(card('c2').querySelector('.task-ask-input')).toBe(next);
      expect(next.value).toBe('half a sen');
      expect(card('c2').querySelector('.task-ask-notice')?.textContent).toBe('回答送到了，补的那句没送到。');
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('still puts the cards in their order when that changed', () => {
    show([task('p1', { type: 'user_plugin' }), task('c2')]);
    expect(order()).toEqual(['c2', 'p1']);
    show([task('p1', { type: 'user_plugin' }), task('c2'), task('c3')]);
    expect(order()).toEqual(['c2', 'c3', 'p1']);
    // The same cards, told in another order: put so, though none came or went.
    show([task('c3'), task('c2'), task('p1', { type: 'user_plugin' })]);
    expect(order()).toEqual(['c3', 'c2', 'p1']);
    show([task('c3')]);
    expect(order()).toEqual(['c3']);
  });

  it('shows the next question in place of the last with its buttons held back, and none once the task is at work', () => {
    vi.useFakeTimers();
    show([task('c1', { status: 'waiting_user', question: permission() })]);
    expect(card('c1').querySelector('[data-choice="once"]').disabled).toBe(false);
    show([task('c1', { status: 'waiting_user', question: permission('q2', 'rm -rf dist') })]);
    expect(document.querySelectorAll('.task-ask').length).toBe(1);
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
});

// A task agent's own task agents are not shown as tasks: what they ask comes with the task shown
// above them (`sub_questions`, the one that asked first first), hung under its card by a line.
describe('what the task agents a task agent started ask', () => {
  const below = (id, question, over = {}) => ({ id, name: `agent-${id}`, title: `job ${id}`, question, ...over });
  const asking = (id, subs, over = {}) => task(id, { sub_questions: subs, ...over });
  const block = id => document.querySelector(`.task-sub-asks[data-task-id="${id}"]`);
  const row = (id, sub) => block(id)?.querySelector(`.task-sub-ask[data-sub-id="${sub}"]`);
  const subs = id => [...(block(id)?.querySelectorAll('.task-sub-ask') || [])].map(node => node.dataset.subId);
  const opened = (id, sub) => {
    const box = row(id, sub)?.querySelector('.task-ask');
    return box && box.style.display !== 'none' ? box : null;
  };
  const head = (id, sub) => row(id, sub).querySelector('.task-sub-ask-head');
  const list = () => [...document.getElementById('agent-task-list').children].filter(node => node.id !== 'agent-task-empty');

  it('hangs what one asks under the card of the task, outside it, while it waits', () => {
    show([asking('c1', [below('c2', permission('q2'))]), task('c5')]);
    // Not in the card, which goes on saying the task is at work: right under it.
    expect(card('c1').querySelector('.task-ask')).toBeNull();
    expect(card('c1').querySelector('.task-status-badge').textContent).toBe('运行中');
    expect(list()).toEqual([card('c1'), block('c1'), card('c5')]);
    // Who asks, and what, with the ways to answer.
    expect(row('c1', 'c2').querySelector('.task-sub-ask-who').textContent).toBe('job c2 · agent-c2');
    expect(row('c1', 'c2').querySelector('.task-sub-ask-badge').textContent).toBe('等你回话');
    expect(opened('c1', 'c2').querySelector('.task-ask-line').textContent).toBe('run the command npm test');
    expect(opened('c1', 'c2').querySelector('[data-choice="once"]').disabled).toBe(false);
    expect(block('c5')).toBeNull();

    // Answered (it asks no more): taken away. And with the task, once that is gone.
    show([asking('c1', []), task('c5')]);
    expect(block('c1')).toBeNull();
    show([asking('c1', [below('c2', permission('q2'))]), task('c5')]);
    show([task('c5')]);
    expect(document.querySelectorAll('.task-sub-asks').length).toBe(0);
    // Nothing a card can show is not drawn.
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
    const words = { 'agent.taskHud.title': 'Tasks', 'agent.ask.once': 'Just once', 'agent.taskHud.statusWaitingUser': 'Waiting for you' };
    window.t = key => words[key] || key;
    try {
      hud.refreshHudI18n();
      hud._doUpdateAgentTaskHUD();
      expect(opened('c1', 'c3').querySelector('[data-choice="once"]').textContent).toBe('Just once');
      expect(row('c1', 'c3').querySelector('.task-sub-ask-badge').textContent).toBe('Waiting for you');
      expect(opened('c1', 'c2')).toBeNull();
      // Drawn anew for the language, not put in the place of another: not held back.
      expect(opened('c1', 'c3').querySelector('[data-choice="once"]').disabled).toBe(false);
      expect(document.querySelectorAll('.task-sub-asks').length).toBe(1);
    } finally {
      delete window.t;
    }
  });

  it('lets go of what was asked under a task once its card is gone', () => {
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

  it('says on the card of the task that a sentence added to the answer was not taken', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ success: true, note_taken: false }) })));
    try {
      show([asking('c1', [below('c2', permission('q2'))])]);
      opened('c1', 'c2').querySelector('[data-choice="deny"]').click();
      // It goes on at once, and what it asked is taken away before the answer is back.
      show([asking('c1', [])]);
      await vi.advanceTimersByTimeAsync(0);
      expect(card('c1').querySelector('.task-ask-notice')?.textContent).toBe('回答送到了，补的那句没送到。');
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('opens the one that asked first and folds the others into a line each, opened by a press', () => {
    show([asking('c1', [below('c2', wordsAsk('q2')), below('c3', permission('q3', 'git push')), below('c4', permission('q4'))])]);
    expect(subs('c1')).toEqual(['c2', 'c3', 'c4']);
    expect(opened('c1', 'c2')).toBeTruthy();
    // The others are a line each, nothing drawn in them until they are opened.
    expect(row('c1', 'c3').querySelector('.task-ask')).toBeNull();
    expect(row('c1', 'c4').querySelector('.task-ask')).toBeNull();
    expect([head('c1', 'c2'), head('c1', 'c3')].map(node => node.getAttribute('aria-expanded'))).toEqual(['true', 'false']);
    // The line goes on down past every one but the last.
    expect(['c2', 'c3', 'c4'].map(id => row('c1', id).querySelector('.task-sub-ask-trunk').style.display)).toEqual(['', '', 'none']);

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
    expect(document.querySelectorAll('.task-sub-ask .task-ask:not([style*="display: none"])').length).toBe(1);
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

  it('says who asks by what it does, and by its name where that says more', () => {
    show([asking('c1', [below('c2', permission('q2'), { title: 'agent-c2' }), below('c3', permission('q3'), { title: '', name: '' })])]);
    expect(row('c1', 'c2').querySelector('.task-sub-ask-who').textContent).toBe('agent-c2');
    expect(row('c1', 'c3').querySelector('.task-sub-ask-who').textContent).toBe('使魔');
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
    // Once the task's card was gone, one that asks under it later is the first there again: not held back.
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
    expect(row('c1', 'c2').querySelectorAll('.task-ask').length).toBe(1);
    expect(opened('c1', 'c2').querySelector('.task-ask-line').textContent).toBe('run the command rm -rf dist');
    expect(opened('c1', 'c2').querySelector('[data-choice="once"]').disabled).toBe(true);
    vi.advanceTimersByTime(window.NekoPowerAsk.SETTLE_MS);
    // Back at work for a moment, and asking the next thing: held back all the same.
    show([asking('c1', [])]);
    show([asking('c1', [below('c2', permission('q8', 'git push'))])]);
    expect(opened('c1', 'c2').querySelector('[data-choice="once"]').disabled).toBe(true);
  });

  it('leaves the line being typed into alone while the tasks are updated', async () => {
    const two = [below('c2', wordsAsk('q2')), below('c3', permission('q3'))];
    show([asking('c1', two), task('c5')]);
    const input = opened('c1', 'c2').querySelector('.task-ask-input');
    const taken = [];
    const watch = new MutationObserver(records => records.forEach(record => taken.push(...record.removedNodes)));
    watch.observe(document.getElementById('agent-task-list'), { childList: true, subtree: true });
    input.focus();
    input.value = 'use pn';
    show([asking('c1', two, { progress: 0.5 }), task('c5', { progress: 0.4 })]);
    show([task('c6'), asking('c1', two, { progress: 0.6 }), task('c5', { progress: 0.4 })]);
    expect(document.activeElement).toBe(input);
    expect(input.value).toBe('use pn');
    await Promise.resolve();
    expect(taken.includes(block('c1')) || taken.includes(row('c1', 'c2'))).toBe(false);
    watch.disconnect();
  });

  it('neither moves the HUD nor counts as a press on the card when pressed', () => {
    show([asking('c1', [below('c2', permission('q2'))])]);
    const pressed = vi.fn();
    document.getElementById('agent-task-list').addEventListener('mousedown', pressed);
    document.getElementById('agent-task-list').addEventListener('click', pressed);
    head('c1', 'c2').dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    head('c1', 'c2').click();
    expect(pressed).not.toHaveBeenCalled();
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
      const heavyCases = [
        {
          id: 'self-settings:Lan:persona',
          question: {
            kind: 'permission',
            id: 'q-hud-persona',
            category: 'self_persona',
            options: ['always', 'once', 'deny'],
            question: 'Switch persona preset?',
            detail: {
              setting_change: {
                setting_key: 'character.persona_preset',
                risk: 'persona',
                restarts_session: true,
                clears_recent_history: true,
                conflict_warnings: [{ code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' }],
                diffs: [{ field: 'character.persona_preset', before: 'default\nline2', after: 'tsundere\nline2' }],
              },
            },
          },
        },
        {
          id: 'self-settings:Lan:restart',
          question: {
            kind: 'permission',
            id: 'q-hud-restart',
            category: 'self_setting',
            options: ['once', 'deny'],
            line: 'Change voice?',
            detail: {
              setting_change: {
                setting_key: 'character.voice_id',
                risk: 'medium',
                restarts_session: true,
                clears_recent_history: false,
                conflict_warnings: [],
                diffs: [{ field: 'character.voice_id', before: 'v1', after: 'v2' }],
              },
            },
          },
        },
        {
          id: 'self-settings:Lan:history',
          question: {
            kind: 'permission',
            id: 'q-hud-history',
            category: 'self_setting',
            options: ['once', 'deny'],
            line: 'Change language?',
            detail: {
              setting_change: {
                setting_key: 'character.language_preference',
                risk: 'medium',
                restarts_session: false,
                clears_recent_history: true,
                conflict_warnings: [],
                diffs: [{ field: 'character.language_preference', before: 'zh', after: 'en' }],
              },
            },
          },
        },
        {
          id: 'self-settings:Lan:conflict',
          question: {
            kind: 'permission',
            id: 'q-hud-conflict',
            category: 'self_setting',
            options: ['once', 'deny'],
            line: 'Enable vision?',
            detail: {
              setting_change: {
                setting_key: 'proactive.vision_enabled',
                risk: 'medium',
                restarts_session: false,
                clears_recent_history: false,
                conflict_warnings: [{ code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' }],
                diffs: [{ field: 'proactive.vision_enabled', before: false, after: true }],
              },
            },
          },
        },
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
        kind: 'permission',
        id: 'q-setting-hud-light',
        category: 'self_setting',
        options: [],
        choices: ['always', 'once', 'deny'],
        line: 'Update proactive mode?',
        detail: {
          setting_change: {
            setting_key: 'proactive.mode',
            risk: 'medium',
            restarts_session: false,
            clears_recent_history: false,
            conflict_warnings: [],
            diffs: [{ field: 'proactive.mode', before: 'x'.repeat(100) + '\nline2', after: 'y'.repeat(100) + '\nline2' }],
          },
        },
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
      expect(diffsBox.style.display).not.toBe('none');
      expect(diffsBox.textContent).toContain('x'.repeat(100) + '\nline2');
      cLight.querySelector('[data-ask-setting-diff="toggle"]').click();
      expect(diffsBox.style.display).toBe('none');
      cLight.querySelector('[data-ask-setting-diff="toggle"]').click();
      expect(diffsBox.style.display).not.toBe('none');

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
        kind: 'permission',
        id: 'q-hud-locale-summary',
        category: 'self_persona',
        options: ['once', 'deny'],
        line: 'Change character.persona_preset: default -> frail_younger_sister',
        detail: {
          setting_change: {
            setting_key: 'character.persona_preset',
            risk: 'persona',
            target_name: 'Lan',
            restarts_session: true,
            clears_recent_history: true,
            conflict_warnings: [],
            diffs: [{ field: 'character.persona_preset', before: null, after: 'frail_younger_sister' }],
          },
        },
      };
      show([task('self-settings:Lan:heavy-locale', { status: 'waiting_user', question: heavyPresetQuestion })]);
      const cHeavyLoc = card('self-settings:Lan:heavy-locale');
      expect(cHeavyLoc.querySelector('.task-ask')?.dataset.tier).toBe('heavy');
      expect(cHeavyLoc.querySelector('.task-ask-line')?.textContent).toBe('人设预设 · Lan: 默认 → 病弱妹妹');
      expect(cHeavyLoc.querySelector('.task-ask-line')?.textContent).not.toContain('Change character.persona_preset');

      const lightBoolQuestion = {
        kind: 'permission',
        id: 'q-hud-bool-locale',
        category: 'self_setting',
        options: ['once', 'deny'],
        line: 'Change autoMemoryRecallEnabled: on -> off',
        detail: {
          setting_change: {
            setting_key: 'autoMemoryRecallEnabled',
            risk: 'medium',
            restarts_session: false,
            clears_recent_history: false,
            conflict_warnings: [],
            diffs: [{ field: 'autoMemoryRecallEnabled', before: true, after: false }],
          },
        },
      };
      show([task('self-settings:Lan:light-bool', { status: 'waiting_user', question: lightBoolQuestion })]);
      const cLightBool = card('self-settings:Lan:light-bool');
      expect(cLightBool.querySelector('.task-ask-line')).toBeNull();
      expect(cLightBool.querySelector('[data-setting-diff-before]')?.textContent).toContain('开启');
      expect(cLightBool.querySelector('[data-setting-diff-after]')?.textContent).toContain('关闭');

      // 3. Non-self-setting permission card keeps command/whole precedence over questionText,
      //    and empty options array falls back to choices.
      const cmdView = window.NekoPowerAsk.view({
        kind: 'permission',
        id: 'q-cmd-prec',
        options: [],
        choices: ['once', 'deny'],
        question: 'Friendly description',
        detail: { command: 'pytest -q' },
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
        {
          id: 'self-settings:Lan:i18next-default-loc',
          warning: { code: 'privacy_mode_blocks_vision' },
          expected: 'Privacy mode is active; change it manually in Privacy Settings.',
        },
        {
          id: 'self-settings:Lan:i18next-explicit-loc',
          warning: { code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' },
          expected: 'Conflicts with custom prompt in Character Card Manager.',
        },
        {
          id: 'self-settings:Lan:i18next-main-switch',
          warning: { code: 'proactive_main_switch_off' },
          expected: 'Proactive Chat is currently turned off.',
        },
        {
          id: 'self-settings:Lan:i18next-missing-loc',
          warning: { code: 'custom_loc_only', message: 'Voice session is currently starting.' },
          expected: 'Voice session is currently starting.',
        },
      ];
      for (const item of cases) {
        show([task(item.id, {
          status: 'waiting_user',
          question: {
            kind: 'permission',
            id: `q-${item.id}`,
            category: 'self_setting',
            options: ['once', 'deny'],
            line: 'Enable setting?',
            detail: {
              setting_change: {
                setting_key: 'proactive.vision_enabled',
                risk: 'medium',
                conflict_warnings: [item.warning],
                diffs: [{ field: 'proactive.vision_enabled', before: false, after: true }],
              },
            },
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

  it('falls back to /api/agent/questions?local_only=1 on HTTP 502 and preserves existing task cards while surfacing local self-settings cards', async () => {
    const existingTask = task('c-running', { status: 'waiting_user', question: permission('q-running') });
    show([existingTask]);
    const localCard = {
      task_id: 'self-settings:Lan:q-502',
      title: 'Change setting',
      question: {
        kind: 'permission',
        id: 'q-502',
        category: 'self_setting',
        options: ['once', 'deny'],
        line: 'Update proactive mode?',
        detail: {
          setting_change: {
            setting_key: 'proactive.mode',
            risk: 'medium',
            restarts_session: false,
            clears_recent_history: false,
            conflict_warnings: [],
            diffs: [{ field: 'proactive.mode', before: 'chat', after: 'silent' }],
          },
        },
      },
    };
    const seenUrls = [];
    const seenSignals = [];
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      seenUrls.push(String(url));
      seenSignals.push(init && init.signal);
      if (String(url) === '/api/agent/questions') {
        return { ok: false, status: 502, json: async () => ({ detail: 'agent_unreachable' }) };
      }
      if (String(url) === '/api/agent/questions?local_only=1') {
        return { ok: true, status: 200, json: async () => ({ questions: [localCard], agent_unreadable: true }) };
      }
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
      'agent.taskHud.title': '任务',
      'agent.hudNotice.taskFailed.hostRestart': '喵能力中途重启了，这件事没有办完。',
      'agent.hudNotice.usageLimitStopped': '已达单件用量上限（已用 {{used}} token），任务已停止。',
    };
    const jaWords = {
      'agent.taskHud.title': 'タスク',
      'agent.hudNotice.taskFailed.hostRestart': 'NekoPower が途中で再起動したため完了できませんでした。',
      'agent.hudNotice.usageLimitStopped': '1件あたりの上限（{{used}} トークン使用）に達したため停止しました。',
    };
    let activeDict = zhWords;
    window.t = (key) => (Object.prototype.hasOwnProperty.call(activeDict, key) ? activeDict[key] : key);
    try {
      const restartTask = task('c-restart', {
        status: 'failed',
        outcome_brief: 'NekoPower restarted in the middle of this, so it was not finished.',
        ui_notice: {
          parts: [{
            key: 'agent.hudNotice.taskFailed.hostRestart',
            fallback: 'NekoPower restarted in the middle of this, so it was not finished.',
          }],
        },
      });
      const usageTask = task('c-usage', {
        status: 'blocked',
        outcome_brief: 'This task reached the usage limit set for one task (3k tokens used).',
        ui_notice: {
          parts: [{
            key: 'agent.hudNotice.usageLimitStopped',
            params: { used: '3k' },
            fallback: 'This task reached the usage limit set for one task (3k tokens used).',
          }],
        },
      });

      show([restartTask, usageTask]);
      expect(card('c-restart').querySelector('.task-card-desc')?.textContent).toBe('喵能力中途重启了，这件事没有办完。');
      expect(card('c-usage').querySelector('.task-card-desc')?.textContent).toBe('已达单件用量上限（已用 3k token），任务已停止。');

      // Switch UI language to Japanese and refresh HUD i18n -> re-translates from structured ui_notice.
      activeDict = jaWords;
      hud.refreshHudI18n();
      hud._doUpdateAgentTaskHUD();
      expect(card('c-restart').querySelector('.task-card-desc')?.textContent).toBe('NekoPower が途中で再起動したため完了できませんでした。');
      expect(card('c-usage').querySelector('.task-card-desc')?.textContent).toBe('1件あたりの上限（3k トークン使用）に達したため停止しました。');

      // Unknown key smoothly falls back to part.fallback / outcome_brief.
      activeDict = { 'agent.taskHud.title': 'Tasks' };
      hud.refreshHudI18n();
      hud._doUpdateAgentTaskHUD();
      expect(card('c-restart').querySelector('.task-card-desc')?.textContent).toBe('NekoPower restarted in the middle of this, so it was not finished.');
    } finally {
      delete window.t;
    }
  });

  it('keeps HUD compact rows concise for worktree ui_notice with prefix_text/has_prefix and interpolates single-pass', () => {
    const dict: Record<string, string> = {
      'agent.taskHud.title': '任务',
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
          parts: [{
            key: 'agent.hudNotice.treeLanded.files',
            params: { count: 3 },
            fallback: 'Landed 3 files.',
          }],
        },
      });
      const blockedTask = task('c-tree-blocked', {
        status: 'blocked',
        outcome_brief: '尝试更新配置但遇到冲突',
        ui_notice: {
          has_prefix: true,
          parts: [{
            key: 'agent.hudNotice.treeNotLanded.conflicts',
            params: { detail: 'literal {other}', other: 'auth.ts' },
            fallback: 'Changes were not landed.',
          }],
        },
      });

      show([landedTask, blockedTask]);
      const landedDesc = card('c-tree-done').querySelector('.task-card-desc');
      expect(landedDesc?.textContent).toBe('已完成认证逻辑重构');
      expect(landedDesc?.textContent).not.toContain('# Full Report Heading');
      expect(landedDesc?.getAttribute('title')).toContain('已将 3 个文件落地到工作目录。');

      const blockedDesc = card('c-tree-blocked').querySelector('.task-card-desc');
      expect(blockedDesc?.textContent).toBe('改动未能落地（冲突：literal {other}，涉及 auth.ts）。');
    } finally {
      delete window.t;
    }
  });
});
