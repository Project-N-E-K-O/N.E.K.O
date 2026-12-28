// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { initCrossWindowBus } from '../foundation/cross-window-bus';
import { initAppTerminalControl } from '../foundation/app-terminal-control';
import type { TerminalGlobals } from '../foundation/terminal-types';
import type { BusHandler, BusRuntime, HostBus } from '../foundation/messaging-types';
import { init as initAsk } from './app-nekopower-ask';
import { handleScreenInspection } from '../media/app-screen-inspection';
import type { DecisionPromptOptions } from './prompt-types';
import type { AskMessage, AskWindow } from './nekopower-ask-types';

describe('desktop role confirmation routing', () => {
  const messages: AskMessage[] = [];
  const calls: { headers: Record<string, string> }[] = [];
  let asks: AskWindow['NekoPowerAsk'];
  let waiting = false;
  const taskId = 'role-action:early';
  const card = {
    task_id: taskId, lanlan_name: 'Lan',
    question: { id: 'q2', kind: 'confirmation', question: 'Clear this bookmark?' },
  };

  const listeners: [string, EventListenerOrEventListenerObject][] = [];
  beforeEach(() => {
    const listen = window.addEventListener.bind(window);
    vi.spyOn(window, 'addEventListener').mockImplementation((type, listener, options) => {
      listeners.push([type, listener]);
      listen(type, listener, options);
    });
    messages.length = calls.length = 0;
    waiting = false;
    document.documentElement.setAttribute('data-neko-role-runtime', '1');
    vi.stubGlobal('lanlan_config', { lanlan_name: 'Lan' });
    vi.stubGlobal('NekoPowerAsk', undefined);
    vi.stubGlobal('reactChatWindowHost', {
      appendMessage(message: AskMessage) { messages.push(message); },
      updateMessage(id: string, patch: Partial<AskMessage>) {
        Object.assign(messages.find(message => message.id === id) ?? {}, patch);
      },
    });
    vi.stubGlobal('fetch', async (_url: string, options: { headers: Record<string, string> }) => {
      calls.push(options);
      const show = waiting && options.headers['X-Neko-Action-Scope'] === 'pet-Lan';
      return { ok: true, status: 200, json: async () => ({ questions: show ? [card] : [] }) };
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    listeners.splice(0).forEach(([type, listener]) => window.removeEventListener(type, listener));
    vi.unstubAllGlobals();
    vi.useRealTimers();
    document.documentElement.removeAttribute('data-neko-role-runtime');
  });

  function terminal() {
    const state = { socket: { readyState: WebSocket.OPEN, send: vi.fn() } };
    vi.stubGlobal('appState', state);
    vi.stubGlobal('nekoTerminalControl', undefined);
    initAppTerminalControl();
    const control = (window as unknown as TerminalGlobals).nekoTerminalControl!;
    return { control, state };
  }

  async function windowFixture(mode = 'ready') {
    vi.useFakeTimers();
    const { control, state } = terminal();
    initAsk();
    asks = (window as unknown as AskWindow).NekoPowerAsk;
    control.receive({ event: 'action_scope', action_scope: 'pet-Lan' });
    const title = 'Synthetic Editor <i>draft</i>';
    const sources = [{ id: 'screen:1', name: 'Desktop' }, { id: 'window:9', name: 'Other' },
      { id: 'window:24:0', name: title }];
    if (mode === 'old') delete asks.onWindowQuestion;
    if (mode === 'duplicate') sources[1].name = title;
    if (mode === 'missing') sources[2].name = '';
    if (mode === 'partial') sources[1].name = ' ';
    if (mode === 'sharing') vi.stubGlobal('nekoSessionControl', { isScreenSharing: () => true });
    const capture = vi.fn(async (_id: string) => ({ success: true, dataUrl: 'synthetic' }));
    vi.stubGlobal('getDesktopCaptureProvider', () => ({
      sourceEnumerationMayPrompt: false, getSources: async () => sources, captureSourceAsDataUrl: capture,
    }));
    const overlay = document.createElement('div');
    const body = document.createElement('div');
    body.className = 'modal-body';
    overlay.appendChild(body);
    let decide!: (choice: string | null) => void;
    const prompt = vi.fn((options: DecisionPromptOptions) => new Promise<string | null>(resolve => {
      decide = choice => { options.onResolve?.(choice, { overlay }); resolve(choice); };
      options.onShown?.({ overlay, close: decide });
    }));
    vi.stubGlobal('showDecisionPrompt', prompt);
    const request = 'a'.repeat(32);
    const frame = {
      task_id: taskId, question_id: 'q2', lanlan_name: 'Lan', action_scope: 'pet-Lan', question: null,
      window_confirmation: { question: 'Lan — window 2?', overview_request_id: request,
        window_id: 'window:24:0', window_number: 2, expires_in_ms: 1000 },
    };
    const run = (args: Parameters<typeof handleScreenInspection>[0]) =>
      handleScreenInspection(args, state as unknown as Parameters<typeof handleScreenInspection>[1],
        state.socket as unknown as WebSocket);
    await run({ operation: 'overview', request_id: request });
    const follow = () => run({ operation: 'window', request_id: 'next', scope: 'desktop',
      overview_request_id: request, window_id: 'window:24:0' });
    expect(capture.mock.calls).toEqual([['screen:1']]);
    const receipt = JSON.parse(state.socket.send.mock.calls[0][0]);
    return { frame, sources, capture, title, body, prompt, follow, control, receipt, choose: (value: string) => decide(value) };
  }

  it.each([
    ['old', undefined], ['sharing', undefined], ['duplicate', undefined],
    ['ready', [1, 2]], ['partial', [2]], ['missing', [1]],
  ] as const)('reports only identifiable original positions on the overview: %s', async (mode, positions) => {
    const f = await windowFixture(mode);
    expect(f.receipt.window_confirmation_numbers).toEqual(positions);
    expect(f.receipt.windows.map((w: {id: string}) => w.id)).toEqual(['window:9', 'window:24:0']);
    asks.receive(f.frame);
    expect(f.prompt.mock.calls.length).toBe(positions?.some(n => n === 2) ? 1 : 0);
    expect(calls).toEqual([]);
    expect(messages).toEqual([]);
    window.dispatchEvent(new Event('pagehide'));
  });

  it('shows only the controller the actual window and takes the clicked target once even if sources reorder', async () => {
    const f = await windowFixture();
    asks.receive(f.frame);
    asks.receive(f.frame);
    expect(f.prompt).toHaveBeenCalledTimes(1);
    expect(f.body.textContent).toBe(f.title);
    expect(f.body.querySelector('i')).toBeNull();
    expect(f.prompt.mock.calls[0][0].buttons[0].value).toBe('no');
    expect(JSON.stringify(f.prompt.mock.calls)).not.toContain(f.title);
    expect(messages).toEqual([]);
    expect(calls).toEqual([]);
    f.choose('yes');
    expect(f.body.textContent).toBe('');
    await vi.advanceTimersByTimeAsync(0);
    expect(calls).toHaveLength(1);
    expect(calls[0].headers['X-Neko-Action-Scope']).toBe('pet-Lan');
    expect(JSON.parse((calls[0] as unknown as RequestInit).body as string)).toEqual({
      question_id: 'q2', choice: 'yes', window_id: 'window:24:0',
    });
    asks.receive({ task_id: taskId, question_id: 'q2', question: null });
    f.sources.reverse();
    await f.follow();
    await f.follow();
    expect(f.capture.mock.calls).toEqual([['screen:1'], ['window:24:0']]);
    expect(messages).toEqual([]);
  });

  it.each(['closed', 'expired', 'demoted', 'wrong-id', 'wrong-overview', 'old-client', 'other-role', 'other-controller'])
  ('does not offer an ordinary fallback or take a late click on %s', async mode => {
    const f = await windowFixture();
    if (mode === 'wrong-id') f.frame.window_confirmation.window_id = 'window:9';
    if (mode === 'wrong-overview') f.frame.window_confirmation.overview_request_id = 'b'.repeat(32);
    if (mode === 'other-role') f.frame.lanlan_name = 'Other';
    if (mode === 'other-controller') f.frame.action_scope = 'other';
    if (mode === 'old-client') delete asks.onWindowQuestion;
    asks.receive(f.frame);
    if (mode === 'closed') asks.receive({ task_id: taskId, question_id: 'q2', question: null });
    if (mode === 'expired') await vi.advanceTimersByTimeAsync(1000);
    if (mode === 'demoted') f.control.receive({ event: 'role', role: 'readonly' });
    if (f.prompt.mock.calls.length) f.choose('yes');
    await vi.advanceTimersByTimeAsync(0);
    await f.follow();
    expect(f.body.textContent).toBe('');
    expect(calls).toEqual([]);
    expect(messages).toEqual([]);
    expect(f.capture.mock.calls).toEqual([['screen:1']]);
  });

  it.each(['renamed', 'gone', 'duplicate', 'declined'])('does not take a %s window', async mode => {
    const f = await windowFixture();
    asks.receive(f.frame);
    f.choose(mode === 'declined' ? 'no' : 'yes');
    await vi.advanceTimersByTimeAsync(0);
    if (mode === 'renamed') f.sources[2].name = 'Reused ID';
    if (mode === 'gone') f.sources.pop();
    if (mode === 'duplicate') f.sources.push({ ...f.sources[2] });
    await f.follow();
    expect(f.capture.mock.calls).toEqual([['screen:1']]);
    expect(calls).toHaveLength(1);
    expect(JSON.stringify(calls)).not.toContain(f.title);
  });

  it('keeps all tool parameters in a keyboard-scrollable confirmation', () => {
    terminal();
    initAsk();
    asks = (window as unknown as AskWindow).NekoPowerAsk;
    const question = JSON.stringify({ task: '海'.repeat(1600) + '-END' });
    const box = asks.render({
      taskId, question: { ...card.question, category: 'tool_arguments', question },
    });
    const line = box.querySelector<HTMLElement>('.task-ask-line')!;
    expect(line.textContent).toBe(question);
    expect(line.tabIndex).toBe(0);
    expect(line.style.overflowY).toBe('auto');
  });

  it('resyncs a partial first read once and keeps scope out of ordinary page identity and history', async () => {
    const { control } = terminal();
    initAsk();
    asks = (window as unknown as AskWindow).NekoPowerAsk;
    waiting = true;
    const first = asks.sync();
    const scope = { event: 'action_scope', action_scope: 'pet-Lan' } as const;
    control.receive(scope);
    control.receive(scope);
    await first;
    expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual([undefined, 'pet-Lan']);
    expect(messages[0]?.blocks[0].state).toBe('pending');
    expect(JSON.stringify([messages, control.stampPage({}), control.urlQuery()])).not.toContain('pet-Lan');
    control.receive({ event: 'role', role: 'readonly' });
    expect(control.actionScope()).toBe('');
    expect(messages[0].blocks[0].state).toBe('closed');
    expect(await asks.answer(taskId, 'q2', { choice: 'yes' })).toMatchObject({ ok: false });
    expect(calls).toHaveLength(2);
  });

  it.each(['before', 'after'])('reconciles a reconnect when its scope arrives %s the queued read', async timing => {
    vi.useFakeTimers();
    const { control, state } = terminal();
    initAsk();
    asks = (window as unknown as AskWindow).NekoPowerAsk;
    control.receive({ event: 'action_scope', action_scope: 'old' });
    asks.receive({ ...card, action_scope: 'old' });
    const ordinary = { task_id: 'ordinary', question: { ...card.question, id: 'q3' } };
    let release!: () => void;
    const held = new Promise<void>(resolve => { release = resolve; });
    vi.stubGlobal('fetch', async (_url: string, options: { headers: Record<string, string> }) => {
      calls.push(options);
      if (calls.length === 1) await held;
      return { ok: true, json: async () => ({ questions: [ordinary] }) };
    });
    const oldRead = asks.sync();
    state.socket = { readyState: WebSocket.OPEN, send: vi.fn() };
    const reopened = asks.sync();
    const scope = { event: 'action_scope', action_scope: 'new' } as const;
    if (timing === 'before') control.receive(scope);
    release();
    await Promise.all([oldRead, reopened]);
    if (timing === 'after') {
      expect(messages.map(m => m.blocks[0].state)).toEqual(['pending', 'pending']);
      control.receive(scope);
      await vi.advanceTimersByTimeAsync(0);
    }
    expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual(
      timing === 'before' ? ['old', 'new'] : ['old', undefined, 'new'],
    );
    expect(messages.map(m => m.blocks[0].state)).toEqual(['closed', 'pending']);
  });

  it('does not schedule chat reconciliation for a HUD list read alone', async () => {
    const { control } = terminal();
    initAsk();
    asks = (window as unknown as AskWindow).NekoPowerAsk;
    await asks.waiting();
    control.receive({ event: 'action_scope', action_scope: 'new' });
    expect(calls).toHaveLength(1);
  });

  it('does not carry the scope through demotion, a replaced socket, or a disconnect', () => {
    const { control, state } = terminal();
    control.receive({ event: 'action_scope', action_scope: 'first' });
    expect(control.actionScope()).toBe('first');
    state.socket = { readyState: WebSocket.OPEN, send: vi.fn() };
    expect(control.actionScope()).toBe('');
    window.dispatchEvent(new Event('voice-input-socket-open'));
    control.receive({ event: 'role', role: 'readonly' });
    control.receive({ event: 'action_scope', action_scope: 'old' });
    control.receive({ event: 'role', role: 'controller' });
    expect(control.actionScope()).toBe('');
    control.receive({ event: 'action_scope', action_scope: 'new' });
    expect(control.actionScope()).toBe('new');
    window.dispatchEvent(new CustomEvent('neko:websocket-disconnected', { detail: { source: 'socket_close' } }));
    expect(control.actionScope()).toBe('');
  });

  it('waits for the role reply on reconnect from read-only to sole controller', () => {
    const { control, state } = terminal();
    control.receive({ event: 'role', role: 'readonly' });
    state.socket = { readyState: WebSocket.OPEN, send: vi.fn() };
    window.dispatchEvent(new Event('voice-input-socket-open'));
    control.receive({ event: 'action_scope', action_scope: 'first-on-new-socket' });
    expect(control.actionScope()).toBe('');
    control.receive({ event: 'role', role: 'controller' });
    expect(control.actionScope()).toBe('first-on-new-socket');
  });

  function desktopBus(publish: HostBus['publish']) {
    vi.stubGlobal('__NEKO_MULTI_WINDOW__', true);
    vi.stubGlobal('__nekoCrossWindowBusInstalled', false);
    vi.stubGlobal('nekoCrossWindowBus', undefined);
    vi.stubGlobal('createNekoCrossWindowBus', undefined);
    let deliver: BusHandler = () => {};
    vi.stubGlobal('nekoDesktopHost', { bus: {
      subscribe(fn: BusHandler) { deliver = fn; return () => {}; }, publish,
    } });
    initCrossWindowBus();
    const bus = (window as BusRuntime).nekoCrossWindowBus!;
    expect(bus.getTransportMode()).toBe('electron-ipc');
    return { deliver, destroy: () => bus.destroy() };
  }

  it.each(['/chat', '/chat_full'])('recovers a pending role action on a late desktop %s', async path => {
    const previous = window.location.href;
    window.history.replaceState(null, '', path);
    const bus = desktopBus((topic, value, options) => {
      expect([topic, options.targetScope]).toEqual(['role-action-terminal', 'pet']);
      const request = value as { lanlan_name: string };
      const payload = { ...request, action_scope: 'pet-' + request.lanlan_name };
      const reply = { topic, senderRole: 'pet', targetScope: 'chat', payload } as const;
      bus.deliver({ ...reply, senderRole: 'full-chat', payload: { ...payload, action_scope: 'other-window' } });
      bus.deliver({ ...reply, targetScope: 'others', payload: { ...payload, action_scope: 'wrong-target' } });
      bus.deliver({ ...reply, payload: { ...payload, lanlan_name: 'Else', action_scope: 'other-role' } });
      bus.deliver(reply);
      return { ok: true };
    });
    try {
      vi.stubGlobal('nekoTerminalControl', { actionScope: () => 'chat' });
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      waiting = true;
      await asks.sync();
      expect(messages[0]?.blocks[0].state).toBe('pending');
      await asks.answer(taskId, 'q2', { choice: 'yes' });
      expect(calls[1].headers['X-Neko-Action-Scope']).toBe('pet-Lan');
      waiting = false;
      asks.receive({ ...card, question: null, question_id: 'q2' });
      vi.stubGlobal('lanlan_config', { lanlan_name: 'New' });
      await asks.sync();
      expect(calls[calls.length - 1]?.headers['X-Neko-Action-Scope']).toBe('pet-New');
      expect(messages[0]?.blocks[0].state).toBe('closed');
      expect(messages).toHaveLength(1);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it('lets the pet reply only to its own desktop chat, without relaying the card', () => {
    const publish = vi.fn(() => ({ ok: true }));
    const bus = desktopBus(publish);
    try {
      const { control } = terminal();
      initAsk();
      const request = { topic: 'role-action-terminal', senderRole: 'compact-chat', targetScope: 'pet',
        payload: { request: 'late:1', lanlan_name: 'Lan' } } as const;
      bus.deliver({ ...request, senderRole: 'pet' });
      bus.deliver({ ...request, payload: { ...request.payload, lanlan_name: 'Else' } });
      bus.deliver(request);
      expect(publish).not.toHaveBeenCalled();
      control.receive({ event: 'action_scope', action_scope: 'pet' });
      expect(publish.mock.calls).toEqual([
        [request.topic, { ...request.payload, action_scope: 'pet' }, { targetScope: 'chat' }],
        [request.topic, { ready: true, lanlan_name: 'Lan' }, { targetScope: 'chat' }],
      ]);
    } finally {
      bus.destroy();
    }
  });

  it('announces readiness when the controller was granted before the desktop bus started', () => {
    vi.stubGlobal('__NEKO_MULTI_WINDOW__', true);
    vi.stubGlobal('nekoCrossWindowBus', undefined);
    const { control } = terminal();
    initAsk();
    control.receive({ event: 'action_scope', action_scope: 'already-open' });
    const publish = vi.fn(() => ({ ok: true }));
    const bus = desktopBus(publish);
    try {
      window.dispatchEvent(new Event('DOMContentLoaded'));
      expect(publish.mock.calls).toEqual([
        ['role-action-terminal', { ready: true, lanlan_name: 'Lan' }, { targetScope: 'chat' }],
      ]);
    } finally {
      bus.destroy();
    }
  });

  it.each([true, false])('keeps a restored question while the pet is late, then reconciles waiting=%s', async remains => {
    vi.useFakeTimers();
    const previous = window.location.href;
    window.history.replaceState(null, '', '/chat');
    const publish = vi.fn<HostBus['publish']>((topic, value) => {
      const payload = { ...(value as object), action_scope: 'pet-Lan' };
      setTimeout(() => bus.deliver({ topic, senderRole: 'pet', targetScope: 'chat', payload }), 700);
      return { ok: true };
    });
    const bus = desktopBus(publish);
    try {
      vi.stubGlobal('nekoTerminalControl', { actionScope: () => 'child' });
      const host = (window as unknown as AskWindow).reactChatWindowHost!;
      Object.assign(host, { getState: () => ({ messages }) });
      messages.push({
        id: 'restored', role: 'system', author: 'Lan', time: '', createdAt: 1,
        blocks: [{ type: 'nekopower_ask', taskId, questionId: 'q2', title: 'Lan', question: card.question, state: 'pending', noNote: false }],
      });
      const ordinary = { task_id: 'ordinary', question: { ...card.question, id: 'q3' } };
      vi.stubGlobal('fetch', async (url: string, options: { headers: Record<string, string> }) => {
        calls.push(options);
        const show = remains && options.headers['X-Neko-Action-Scope'] === 'pet-Lan';
        return { ok: url.endsWith('/questions'), status: 409, json: async () => ({ questions: show ? [ordinary, card] : [ordinary] }) };
      });
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      const first = asks.sync();
      await vi.advanceTimersByTimeAsync(500);
      await first;
      expect(messages.map(m => m.blocks[0].state)).toEqual(['pending', 'pending']);
      expect(messages[1].blocks[0].taskId).toBe('ordinary');
      expect(await asks.answer(taskId, 'q2', { choice: 'yes' })).toMatchObject({ ok: false, stale: false });
      expect(calls).toHaveLength(1);
      await vi.advanceTimersByTimeAsync(300);
      expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual([undefined, 'pet-Lan']);
      expect(messages.map(m => m.blocks[0].state)).toEqual([remains ? 'pending' : 'closed', 'pending']);
      expect(publish).toHaveBeenCalledTimes(1);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it.each(['/chat', '/chat_full'])('restores %s without asking the pet while the role runtime is off', async path => {
    vi.useFakeTimers();
    document.documentElement.removeAttribute('data-neko-role-runtime');
    const previous = window.location.href;
    window.history.replaceState(null, '', path);
    // The server never grants a scope, so no pet would ever reply.
    const publish = vi.fn<HostBus['publish']>(() => ({ ok: true }));
    const bus = desktopBus(publish);
    try {
      vi.stubGlobal('nekoTerminalControl', { actionScope: () => '' });
      vi.stubGlobal('fetch', async (_url: string, options: { headers: Record<string, string> }) => {
        calls.push(options);
        return { ok: true, json: async () => ({ questions: [{ ...card, task_id: 'ordinary' }] }) };
      });
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      for (let restores = 1; restores <= 2; restores++) {
        void asks.sync();
        await vi.advanceTimersByTimeAsync(0);
        expect(calls).toHaveLength(restores);
      }
      expect(messages.map(m => m.blocks[0].state)).toEqual(['pending']);
      expect(publish).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(20000);
      expect(calls).toHaveLength(2);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it('refreshes the owner on sync after both the old close and the new opening were missed', async () => {
    const previous = window.location.href;
    window.history.replaceState(null, '', '/chat_full');
    let scope = 'pet-Lan';
    const bus = desktopBus((topic, value) => {
      const payload = { ...(value as object), action_scope: scope };
      bus.deliver({ topic, senderRole: 'pet', targetScope: 'chat', payload });
      return { ok: true };
    });
    try {
      const next = { ...card, task_id: 'role-action:next', question: { ...card.question, id: 'new' } };
      vi.stubGlobal('fetch', async (_url: string, options: { headers: Record<string, string> }) => {
        calls.push(options);
        const rows = scope === 'pet-Lan' ? [card] : [next];
        return { ok: true, json: async () => ({ questions: options.headers['X-Neko-Action-Scope'] === scope ? rows : [] }) };
      });
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      await asks.sync();
      scope = 'replacement';
      await asks.sync();
      expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual(['pet-Lan', 'replacement']);
      expect(messages.map(m => m.blocks[0].state)).toEqual(['closed', 'pending']);
      await asks.answer(next.task_id, 'new', { choice: 'no' });
      expect(calls[2].headers['X-Neko-Action-Scope']).toBe('replacement');
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it.each(['/chat', '/chat_full'])('preserves a queued pet refresh over an older empty snapshot on %s', async path => {
    const previous = window.location.href;
    window.history.replaceState(null, '', path);
    let scope = 'first';
    const bus = desktopBus((topic, value) => {
      const payload = { ...(value as object), action_scope: scope };
      bus.deliver({ topic, senderRole: 'pet', targetScope: 'chat', payload });
      return { ok: true };
    });
    try {
      let release!: () => void;
      let started!: () => void;
      const held = new Promise<void>(resolve => { release = resolve; });
      const fetching = new Promise<void>(resolve => { started = resolve; });
      const next = { ...card, task_id: 'role-action:new', question: { ...card.question, id: 'new' } };
      const states: string[] = [];
      vi.stubGlobal('fetch', async (_url: string, options: { headers: Record<string, string> }) => {
        calls.push(options);
        states.push(messages[0].blocks[0].state);
        if (calls.length === 1) { started(); await held; }
        const rows = options.headers['X-Neko-Action-Scope'] === 'replacement' ? [next] : [];
        return { ok: true, json: async () => ({ questions: rows }) };
      });
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      asks.receive({ ...card, action_scope: scope });
      const first = asks.sync();
      await fetching;
      scope = 'replacement';
      const second = asks.sync();
      release();
      await Promise.all([first, second]);
      expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual(['first', 'replacement']);
      expect(states).toEqual(['pending', 'pending']);
      expect(messages.map(m => m.blocks[0].state)).toEqual(['closed', 'pending']);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it.each(['/chat', '/chat_full'])('retires a still unanswered lookup when %s explicitly reconnects', async path => {
    vi.useFakeTimers();
    const previous = window.location.href;
    window.history.replaceState(null, '', path);
    const requests: string[] = [];
    const bus = desktopBus((topic, value) => {
      const query = value as { request: string };
      requests.push(query.request);
      const first = requests.length === 1;
      const reply = () => bus.deliver({
        topic, senderRole: 'pet', targetScope: 'chat',
        payload: { ...query, action_scope: first ? 'retired' : 'pet-Lan' },
      });
      if (first) setTimeout(reply, 700);
      else reply();
      return { ok: true };
    });
    try {
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      waiting = true;
      const original = asks.sync();
      expect(requests).toHaveLength(1);
      // No cached result. The user reopens the same character on another pet
      // before the first IPC reply arrives. Only the latest pet has this card.
      const reconnect = asks.sync();
      await vi.advanceTimersByTimeAsync(800);
      await Promise.all([original, reconnect]);
      expect(new Set(requests).size).toBe(2);
      expect(messages.map(m => m.blocks[0].state)).toEqual(['pending']);
      await asks.answer(taskId, 'q2', { choice: 'yes' });
      expect(calls[calls.length - 1].headers['X-Neko-Action-Scope']).toBe('pet-Lan');
      expect(calls.some(c => c.headers['X-Neko-Action-Scope'] === 'retired')).toBe(false);
      expect(requests).toHaveLength(2);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it('coalesces explicit recoveries during backoff into one retry that an old reply cannot undo', async () => {
    vi.useFakeTimers();
    const previous = window.location.href;
    window.history.replaceState(null, '', '/chat');
    const publish = vi.fn<HostBus['publish']>((topic, value) => {
      const first = publish.mock.calls.length === 1;
      const reply = () => bus.deliver({
        topic, senderRole: 'pet', targetScope: 'chat',
        payload: { ...(value as object), action_scope: first ? 'retired' : 'pet-Lan' },
      });
      if (first) setTimeout(reply, 700);
      else reply();
      return { ok: true };
    });
    const bus = desktopBus(publish);
    try {
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      waiting = true;
      const first = asks.sync();
      await vi.advanceTimersByTimeAsync(500);
      await first;
      await asks.sync();
      await asks.sync();
      await vi.advanceTimersByTimeAsync(9499);
      expect(publish).toHaveBeenCalledTimes(1);
      expect(calls.some(c => c.headers['X-Neko-Action-Scope'] === 'retired')).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      expect(messages.map(m => m.blocks[0].state)).toEqual(['pending']);
      await vi.advanceTimersByTimeAsync(30000);
      expect(publish).toHaveBeenCalledTimes(2);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it.each([true, false])('answers a newer card after a late close without another IPC lookup (pet online=%s)', async available => {
    vi.useFakeTimers();
    const previous = window.location.href;
    window.history.replaceState(null, '', '/chat');
    const publish = vi.fn<HostBus['publish']>((topic, value) => {
      if (available) bus.deliver({
        topic, senderRole: 'pet', targetScope: 'chat',
        payload: { ...(value as object), action_scope: 'current' },
      });
      return { ok: true };
    });
    const bus = desktopBus(publish);
    try {
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      const next = { ...card, task_id: 'role-action:new', question: { ...card.question, id: 'new' } };
      asks.receive({ ...card, action_scope: 'old' });
      asks.receive({ ...next, action_scope: 'current' });
      asks.receive({ ...card, question: null, question_id: 'q2' });
      expect(messages.map(m => m.blocks[0].state)).toEqual(['closed', 'pending']);
      const answer = asks.answer(next.task_id, 'new', { choice: 'yes' });
      await vi.advanceTimersByTimeAsync(500);
      expect((await answer).ok).toBe(true);
      expect(publish).not.toHaveBeenCalled();
      expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual(['current']);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it.each(['restore', 'queued', 'backoff', 'unanswered retry', 'hud'])('uses one matching readiness notice after an unanswered %s lookup expires', async source => {
    vi.useFakeTimers();
    const previous = window.location.href;
    window.history.replaceState(null, '', '/chat_full');
    const attempts = source === 'queued' || source === 'backoff' ? 2 : 1;
    const responds = source !== 'unanswered retry' && source !== 'hud';
    const publish = vi.fn<HostBus['publish']>((topic, value) => {
      if (responds && publish.mock.calls.length > attempts) bus.deliver({
        topic, senderRole: 'pet', targetScope: 'chat',
        payload: { ...(value as object), action_scope: 'pet-Lan' },
      });
      return { ok: true };
    });
    const bus = desktopBus(publish);
    try {
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      waiting = true;
      const first = source === 'hud' ? asks.waiting() : asks.sync();
      if (source === 'backoff') await vi.advanceTimersByTimeAsync(500);
      const merged = attempts === 2 ? asks.sync() : undefined;
      await vi.advanceTimersByTimeAsync(22000);
      await Promise.all([first, merged]);
      const ready = { topic: 'role-action-terminal', senderRole: 'pet', senderId: 'pet', msgId: 7, targetScope: 'chat',
        payload: { ready: true, lanlan_name: 'Lan' } } as const;
      bus.deliver({ ...ready, payload: { ready: true, lanlan_name: 'Else' } });
      bus.deliver({ ...ready, senderRole: 'compact-chat' });
      expect(publish).toHaveBeenCalledTimes(attempts);
      bus.deliver(ready);
      bus.deliver(ready);
      await vi.advanceTimersByTimeAsync(30000);
      bus.deliver(ready); // Even an unanswered readiness-triggered retry cannot arm itself.
      await vi.advanceTimersByTimeAsync(1000);
      expect(publish).toHaveBeenCalledTimes(attempts + (source === 'hud' ? 0 : 1));
      expect(messages.map(m => m.blocks[0].state)).toEqual(responds ? ['pending'] : []);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it.each(['/chat', '/chat_full'])('refreshes a bound %s on a new pet readiness notice without reopening', async path => {
    vi.useFakeTimers();
    const previous = window.location.href;
    window.history.replaceState(null, '', path);
    let current = 'old';
    const publish = vi.fn<HostBus['publish']>((topic, value) => {
      bus.deliver({ topic, senderRole: 'pet', senderId: current, msgId: current === 'old' ? 40 : 2,
        targetScope: 'chat', payload: { ...(value as object), action_scope: current } });
      return { ok: true };
    });
    const bus = desktopBus(publish);
    const notice = (senderId: string, msgId: number) => bus.deliver({
      topic: 'role-action-terminal', senderRole: 'pet', senderId, msgId, targetScope: 'chat',
      payload: { ready: true, lanlan_name: 'Lan' },
    });
    try {
      const next = { ...card, task_id: 'role-action:next', question: { ...card.question, id: 'next' } };
      vi.stubGlobal('fetch', async (_url: string, options: { headers: Record<string, string> }) => {
        calls.push(options);
        const rows = current === 'old' ? [card] : [next];
        return { ok: true, json: async () => ({ questions: options.headers['X-Neko-Action-Scope'] === current ? rows : [] }) };
      });
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      await asks.sync();
      current = 'new';
      notice('new', 1);
      notice('new', 1);
      await vi.advanceTimersByTimeAsync(0);
      expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual(['old', 'new']);
      expect(messages.map(m => m.blocks[0].state)).toEqual(['closed', 'pending']);
      notice('old', 39);
      notice('new', 1);
      await vi.advanceTimersByTimeAsync(0);
      expect(publish).toHaveBeenCalledTimes(2);
      expect((await asks.answer(next.task_id, 'next', { choice: 'yes' })).ok).toBe(true);
      expect(calls[2].headers['X-Neko-Action-Scope']).toBe('new');
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it.each(['old first', 'old last', 'old absent', 'new absent', 'after timeout', 'unchanged'])(
    'supersedes a pending scope check on a newer readiness notice (%s)', async timing => {
      vi.useFakeTimers();
      const previous = window.location.href;
      window.history.replaceState(null, '', '/chat');
      const answers: ((scope: string) => void)[] = [];
      const bus = desktopBus((topic, value) => {
        answers.push(scope => bus.deliver({
          topic, senderRole: 'pet', senderId: scope, msgId: scope === 'old' ? 41 : 2, targetScope: 'chat',
          payload: { ...(value as object), action_scope: scope },
        }));
        return { ok: true };
      });
      const ready = (senderId: string, msgId: number) => bus.deliver({
        topic: 'role-action-terminal', senderRole: 'pet', senderId, msgId, targetScope: 'chat',
        payload: { ready: true, lanlan_name: 'Lan' },
      });
      try {
        initAsk();
        asks = (window as unknown as AskWindow).NekoPowerAsk;
        asks.receive({ ...card, action_scope: 'old' });
        ready('old', 40);
        if (timing === 'after timeout') await vi.advanceTimersByTimeAsync(600);
        ready('pet-Lan', 1);
        ready('pet-Lan', 1);
        expect(answers).toHaveLength(2);
        if (timing !== 'old last' && timing !== 'old absent') answers[0]('old');
        expect(calls).toHaveLength(0);
        expect(messages[0].blocks[0].state).toBe('pending');
        waiting = true;
        if (timing !== 'new absent') answers[1](timing === 'unchanged' ? 'old' : 'pet-Lan');
        if (timing === 'old last') answers[0]('old');
        await vi.advanceTimersByTimeAsync(12000);
        const changed = timing !== 'new absent' && timing !== 'unchanged';
        expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual(changed ? ['pet-Lan'] : []);
        expect(messages.map(m => m.blocks[0].state)).toEqual(['pending']);
        expect(answers).toHaveLength(2);
      } finally {
        bus.destroy();
        window.history.replaceState(null, '', previous);
      }
    },
  );

  it.each([
    ['list first', ['pet-Lan', 'pet-Lan'], ['pending']],
    ['reply first', ['pet-Lan'], ['pending']],
    ['ready before fetch', [undefined, 'pet-Lan'], ['pending']],
    ['late reply', ['pet-Lan', 'pet-Lan'], ['pending']],
    ['timeout', ['pet-Lan', 'pet-Lan'], ['pending']],
    ['superseded', ['pet-Lan', 'pet-Lan'], ['pending']],
    ['changed', ['pet-Lan', 'new'], []],
    ['switched role', ['pet-Lan', 'new'], []],
    ['closed', ['pet-Lan', 'pet-Lan'], []],
    ['empty', ['pet-Lan'], []],
    ['hud', ['pet-Lan'], []],
  ] as const)(
    'reconciles only a missed chat snapshot on a readiness check (%s)', async (order, scopes, states) => {
      vi.useFakeTimers();
      const previous = window.location.href;
      window.history.replaceState(null, '', '/chat_full');
      const answers: ((scope: string) => void)[] = [];
      const bus = desktopBus((topic, value) => {
        answers.push(scope => bus.deliver({
          topic, senderRole: 'pet', targetScope: 'chat', payload: { ...(value as object), action_scope: scope },
        }));
        return { ok: true };
      });
      const ready = () => bus.deliver({ topic: 'role-action-terminal', senderRole: 'pet', targetScope: 'chat',
        payload: { ready: true, lanlan_name: 'Lan' } });
      let release!: () => void;
      const held = new Promise<void>(resolve => { release = resolve; });
      const read = window.fetch;
      vi.stubGlobal('fetch', async (...args: Parameters<typeof fetch>) => {
        const result = read(...args);
        if (calls.length === 1) await held;
        return result;
      });
      try {
        initAsk();
        asks = (window as unknown as AskWindow).NekoPowerAsk;
        waiting = order !== 'empty';
        const first = order === 'hud' ? asks.waiting() : asks.sync();
        answers[0]('pet-Lan');
        if (order !== 'ready before fetch') await vi.advanceTimersByTimeAsync(0);
        ready();
        if (order === 'reply first') answers[1]('pet-Lan');
        release();
        await first;
        if (order !== 'reply first') expect(messages).toHaveLength(0);
        if (order === 'late reply') await vi.advanceTimersByTimeAsync(700);
        if (order === 'closed') asks.receive({ ...card, question: null, question_id: 'q2' });
        if (order === 'switched role') {
          vi.stubGlobal('lanlan_config', { lanlan_name: 'Else' });
          window.dispatchEvent(new Event('react-chat-window:messages-cleared'));
        }
        if (order === 'superseded') ready();
        if (order === 'superseded' || order === 'switched role') answers[1]('retired');
        if (order !== 'timeout' && order !== 'reply first') {
          answers[answers.length - 1](order === 'changed' || order === 'switched role' ? 'new' : 'pet-Lan');
        }
        await vi.advanceTimersByTimeAsync(30000);
        expect(messages.map(m => m.blocks[0].state)).toEqual(states);
        expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual(scopes);
        expect(answers).toHaveLength(order === 'superseded' || order === 'switched role' ? 3 : 2);
      } finally {
        bus.destroy();
        window.history.replaceState(null, '', previous);
      }
    },
  );

  it('does not use an empty list sent under the previous scope while checking a replacement', async () => {
    const previous = window.location.href;
    window.history.replaceState(null, '', '/chat_full');
    let release!: () => void;
    let started!: () => void;
    const held = new Promise<void>(resolve => { release = resolve; });
    const reading = new Promise<void>(resolve => { started = resolve; });
    const publish = vi.fn<HostBus['publish']>((topic, value) => {
      if (publish.mock.calls.length === 1) bus.deliver({
        topic, senderRole: 'pet', senderId: 'old', msgId: 1, targetScope: 'chat',
        payload: { ...(value as object), action_scope: 'old' },
      });
      return { ok: true };
    });
    const bus = desktopBus(publish);
    try {
      vi.stubGlobal('fetch', async () => {
        started();
        await held;
        return { ok: true, json: async () => ({ questions: [] }) };
      });
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      asks.receive({ ...card, action_scope: 'old' });
      const first = asks.sync();
      await reading;
      bus.deliver({ topic: 'role-action-terminal', senderRole: 'pet', senderId: 'new', msgId: 1,
        targetScope: 'chat', payload: { ready: true, lanlan_name: 'Lan' } });
      release();
      await first;
      expect(messages[0].blocks[0].state).toBe('pending');
      asks.receive({ ...card, action_scope: 'new' });
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it.each(['frame', 'reply'])('keeps an earlier %s when a notice confirms the same controller', async source => {
    vi.useFakeTimers();
    const previous = window.location.href;
    window.history.replaceState(null, '', '/chat');
    const publish = vi.fn<HostBus['publish']>((topic, value) => {
      bus.deliver({ topic, senderRole: 'pet', senderId: 'active', msgId: publish.mock.calls.length * 2, targetScope: 'chat',
        payload: { ...(value as object), action_scope: 'pet-Lan' } });
      return { ok: true };
    });
    const bus = desktopBus(publish);
    try {
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      if (source === 'frame') asks.receive({ ...card, action_scope: 'pet-Lan' });
      else {
        waiting = true;
        await asks.sync();
        waiting = false; // An unnecessary second snapshot would close the live card.
      }
      const initialReads = calls.length;
      const ready = { topic: 'role-action-terminal', senderRole: 'pet', senderId: 'active', msgId: 3,
        targetScope: 'chat', payload: { ready: true, lanlan_name: 'Lan' } } as const;
      bus.deliver(ready);
      bus.deliver(ready);
      await vi.advanceTimersByTimeAsync(0);
      expect(calls).toHaveLength(initialReads);
      expect(messages[0]?.blocks[0].state).toBe('pending');
      expect((await asks.answer(taskId, 'q2', { choice: 'yes' })).ok).toBe(true);
      expect(calls[initialReads].headers['X-Neko-Action-Scope']).toBe('pet-Lan');
      expect(publish.mock.calls.length).toBeLessThanOrEqual(initialReads + 1);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it('can reconcile successive pet changes on a bridge without message numbers', async () => {
    vi.useFakeTimers();
    const previous = window.location.href;
    window.history.replaceState(null, '', '/chat');
    let scope = 'first';
    const bus = desktopBus((topic, value) => {
      bus.deliver({ topic, senderRole: 'pet', targetScope: 'chat', payload: { ...(value as object), action_scope: scope } });
      return { ok: true };
    });
    try {
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      await asks.sync();
      for (scope of ['second', 'second', 'third']) {
        bus.deliver({ topic: 'role-action-terminal', senderRole: 'pet', targetScope: 'chat',
          payload: { ready: true, lanlan_name: 'Lan' } });
        await vi.advanceTimersByTimeAsync(0);
      }
      expect(calls.map(c => c.headers['X-Neko-Action-Scope'])).toEqual(['first', 'second', 'third']);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });

  it('shares a missed desktop lookup across question polls and retries on a later sync', async () => {
    vi.useFakeTimers();
    const previous = window.location.href;
    window.history.replaceState(null, '', '/chat');
    const publish = vi.fn(() => ({ ok: true }));
    const bus = desktopBus(publish);
    try {
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      const pending = Promise.all([asks.sync(), asks.waiting()]);
      await vi.advanceTimersByTimeAsync(500);
      await pending;
      await asks.waiting();
      expect(publish).toHaveBeenCalledTimes(1);
      await vi.advanceTimersByTimeAsync(10000);
      const retry = asks.sync();
      await vi.advanceTimersByTimeAsync(500);
      await retry;
      expect(publish).toHaveBeenCalledTimes(2);
    } finally {
      bus.destroy();
      window.history.replaceState(null, '', previous);
    }
  });
});
