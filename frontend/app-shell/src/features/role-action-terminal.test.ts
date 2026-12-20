// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { initCrossWindowBus } from '../foundation/cross-window-bus';
import type { BusHandler, BusRuntime, HostBus } from '../foundation/messaging-types';
import { init as initAsk } from './app-nekopower-ask';
import type { AskMessage, AskWindow } from './nekopower-ask-types';

describe('desktop role confirmation routing', () => {
  const messages: AskMessage[] = [];
  const calls: { headers: Record<string, string> }[] = [];
  let asks: AskWindow['NekoPowerAsk'];
  let waiting = false;
  const taskId = 'role-action:early';
  const card = {
    task_id: taskId, terminal_pid: 'pet-Lan', lanlan_name: 'Lan',
    question: { id: 'q2', kind: 'confirmation', question: 'Clear this bookmark?' },
  };

  beforeEach(() => {
    messages.length = calls.length = 0;
    waiting = false;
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
      const show = waiting && options.headers['X-Neko-Terminal-Pid'] === 'pet-Lan';
      return { ok: true, status: 200, json: async () => ({ questions: show ? [card] : [] }) };
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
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
      const payload = { ...request, terminal_pid: 'pet-' + request.lanlan_name };
      const reply = { topic, senderRole: 'pet', targetScope: 'chat', payload } as const;
      bus.deliver({ ...reply, senderRole: 'full-chat', payload: { ...payload, terminal_pid: 'other-window' } });
      bus.deliver({ ...reply, targetScope: 'others', payload: { ...payload, terminal_pid: 'wrong-target' } });
      bus.deliver({ ...reply, payload: { ...payload, lanlan_name: 'Else', terminal_pid: 'other-role' } });
      bus.deliver(reply);
      return { ok: true };
    });
    try {
      vi.stubGlobal('nekoTerminalControl', { stampPage(page: { terminal_pid?: string }) { page.terminal_pid = 'chat'; } });
      initAsk();
      asks = (window as unknown as AskWindow).NekoPowerAsk;
      waiting = true;
      await asks.sync();
      expect(messages[0]?.blocks[0].state).toBe('pending');
      await asks.answer(taskId, 'q2', { choice: 'yes' });
      expect(calls[1].headers['X-Neko-Terminal-Pid']).toBe('pet-Lan');
      waiting = false;
      asks.receive({ ...card, question: null, question_id: 'q2' });
      vi.stubGlobal('lanlan_config', { lanlan_name: 'New' });
      await asks.sync();
      expect(calls[calls.length - 1]?.headers['X-Neko-Terminal-Pid']).toBe('pet-New');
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
      vi.stubGlobal('nekoTerminalControl', { stampPage(page: { terminal_pid?: string }) { page.terminal_pid = 'pet'; } });
      initAsk();
      const request = { topic: 'role-action-terminal', senderRole: 'compact-chat', targetScope: 'pet',
        payload: { request: 'late:1', lanlan_name: 'Lan' } } as const;
      bus.deliver({ ...request, senderRole: 'pet' });
      bus.deliver({ ...request, payload: { ...request.payload, lanlan_name: 'Else' } });
      bus.deliver(request);
      expect(publish.mock.calls).toEqual([[
        request.topic, { ...request.payload, terminal_pid: 'pet' }, { targetScope: 'chat' },
      ]]);
    } finally {
      bus.destroy();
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
