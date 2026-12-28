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
    });
    it('skips the chat mirror of a visit line that was already performed', () => {
        const { handlers, events } = setup({ visitMirror: true });
        handlers.assistant_response({ type: 'assistant_response', text: '我来串门啦。', isNewMessage: true, metadata: { kind: 'visit_line' } } as never);
        expect(events.filter(e => e.type === 'neko-assistant-text-delta')).toHaveLength(0);
    });
});
