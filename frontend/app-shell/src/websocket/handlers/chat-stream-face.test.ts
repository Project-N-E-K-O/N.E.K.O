import { describe, expect, it, vi } from 'vitest';
import { createChatStreamHandlers } from './chat-stream';
import type { WebSocketServices } from '../services';

// 表情层的文字事件（neko-assistant-text-delta）：回合建立之后派发；串门台词的聊天栏镜像不派发
function setup(opts: { visitMirror: boolean }) {
    const events: { type: string; detail: Record<string, unknown> }[] = [];
    const S: Record<string, unknown> = { assistantTurnId: null, assistantTurnAwaitingBubble: false };
    const win = {
        dispatchEvent: (e: CustomEvent) => { events.push({ type: e.type, detail: e.detail }); return true; },
    };
    const assistant = new Proxy({
        isVisitAssistantMirrorResponse: () => opts.visitMirror,
        normalizeAssistantTurnId: (id: unknown) => (typeof id === 'string' && id ? id : null),
        getRenderableAssistantChunkText: (t: unknown) => t,
        resolveAssistantRequestId: () => null,
        ensureAssistantTurnStarted: vi.fn(() => { S.assistantTurnId = 'local-1'; }),
    } as Record<string, unknown>, { get: (t, k: string) => (k in t ? t[k] : vi.fn()) });
    const services = { window: win, S, assistant } as unknown as WebSocketServices;
    return { handlers: createChatStreamHandlers(services), events };
}

describe('assistant_response → face text events', () => {
    it('dispatches after the turn exists, with the generated turn id when the server sent none', () => {
        const { handlers, events } = setup({ visitMirror: false });
        handlers.assistant_response({ type: 'assistant_response', text: '你好呀。', isNewMessage: true } as never);
        const face = events.filter(e => e.type === 'neko-assistant-text-delta');
        expect(face).toHaveLength(1);
        expect(face[0].detail.turnId).toBe('local-1');
        expect(face[0].detail).not.toHaveProperty('origin');
    });
    it.each(['chat', 'avatar', 'proactive', 'system'])('only exposes the %s origin enum from the source proof', origin => {
        const { handlers, events } = setup({ visitMirror: false });
        handlers.assistant_response({
            type: 'assistant_response', text: '嗯。', isNewMessage: true,
            chat_original_source: { origin, recordId: 'sample-id', originalTime: '100' },
            metadata: { session_id: 'sample-session' },
        } as never);
        expect(events.find(e => e.type === 'neko-assistant-text-delta')?.detail).toStrictEqual({
            text: '嗯。', turnId: 'local-1', isNewMessage: true, ttsEnabled: true, uiEnabled: true, origin,
        });
    });
    it.each([
        [{ assistant_initiated: true }, 'proactive'],
        [{ assistant_initiated: true, metadata: { mirror: { kind: 'visit_ritual' } } }, 'mirror'],
        [{ meta: {}, metadata: { mirror: { kind: 'soccer', event: { source: 'sample' } } } }, 'mirror'],
        [{ meta: { mirror: { kind: 'visit_ritual' } }, metadata: {} }, 'mirror'],
        [{ meta: { game_route: {} } }, 'mirror'],
        [{ metadata: { source: 'neko_visit' } }, 'mirror'],
        [{ meta: { source: 'game_route' } }, 'mirror'],
        [{ metadata: { passthrough: true } }, 'other'],
        [{ metadata: { kind: 'new_user_icebreaker' } }, 'other'],
        [{ meta: { source: 'agent_callback' } }, 'other'],
        [{ metadata: { source: 'proactive' } }, 'other'],
        [{ metadata: { source: 'unregistered-controller' } }, 'other'],
    ] as const)('keeps external metadata %j out of chat even when the server tagged it chat', (extra, origin) => {
        const { handlers, events } = setup({ visitMirror: false });
        handlers.assistant_response({
            type: 'assistant_response', text: '嗯。', isNewMessage: true,
            chat_original_source: { origin: 'chat' }, ...extra,
        } as never);
        expect(events.find(e => e.type === 'neko-assistant-text-delta')?.detail.origin).toBe(origin);
    });
    it('projects the background flag only onto this reply, never onto later ordinary chat', () => {
        const { handlers, events } = setup({ visitMirror: false });
        const base = { type: 'assistant_response', text: '我在听。', chat_original_source: { origin: 'chat' } };
        handlers.assistant_response({ ...base, isNewMessage: true, assistant_initiated: true } as never);
        handlers.assistant_response({ ...base, isNewMessage: false, assistant_initiated: true } as never);
        handlers.assistant_response({ ...base, isNewMessage: true } as never);
        const emitted = events.filter(e => e.type === 'neko-assistant-text-delta');
        expect(emitted.map(e => e.detail.origin)).toEqual(['proactive', 'proactive', 'chat']);
        for (const event of emitted) expect(event.detail).not.toHaveProperty('assistant_initiated');
    });
    it.each([{ origin: 'private-name' }, { origin: ['chat'] }, { origin: { label: 'avatar' } }, null])(
        'does not expose unexpected proof data %j', proof => {
            const { handlers, events } = setup({ visitMirror: false });
            handlers.assistant_response({
                type: 'assistant_response', text: '嗯。', isNewMessage: true, chat_original_source: proof,
            } as never);
            expect(events.find(e => e.type === 'neko-assistant-text-delta')?.detail.origin).toBe('other');
        },
    );
    it('does not infer the origin of an untagged spoken-only summary from a previous chunk', () => {
        const { handlers, events } = setup({ visitMirror: false });
        handlers.assistant_response({
            type: 'assistant_response', text: '正文', isNewMessage: true, chat_original_source: { origin: 'chat' },
        } as never);
        handlers.assistant_response({
            type: 'assistant_response', text: '摘要', ui_enabled: false, tts_enabled: true, tts_cutover: true,
        } as never);
        const face = events.filter(e => e.type === 'neko-assistant-text-delta');
        expect(face[1].detail).toStrictEqual({
            text: '摘要', turnId: 'local-1', isNewMessage: false, ttsEnabled: true, uiEnabled: false,
        });
    });
    it('skips the chat mirror of a visit line that was already performed', () => {
        const { handlers, events } = setup({ visitMirror: true });
        handlers.assistant_response({ type: 'assistant_response', text: '我来串门啦。', isNewMessage: true, metadata: { kind: 'visit_line' } } as never);
        expect(events.filter(e => e.type === 'neko-assistant-text-delta')).toHaveLength(0);
    });
});
