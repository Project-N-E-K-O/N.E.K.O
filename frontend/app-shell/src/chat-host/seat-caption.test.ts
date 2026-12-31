import { expect, it, vi } from 'vitest';
import type { CompactCaption } from '../chat/adapter-contracts';
import type { BusHandler } from '../foundation/messaging-types';
import { bindSeatCaptions } from './seat-caption';

const sessionId = 'icebreaker-day1-candy-11-abcdef';
const messageId = 'icebreaker-assistant-12-abcdef';
const clip = 1603;
const text = 'One, two... Two and a half! Three!';
const line = { text, cues: [[0, 'One, two...'], [2, 'Two and a half!'], [3, 'Three!']] };
const message = {
    id: messageId, role: 'assistant', blocks: [{ type: 'text', text }],
    icebreaker: { source: 'new_user_icebreaker', day: '1', seatSessionId: sessionId,
        seatClip: clip, nodeId: 'seat-1603', voiceKey: '0-1603' },
};

function scene(mode: 'web' | 'pet' | 'chat', clip = 1603) {
    let caption: CompactCaption | null = null;
    let current: string | undefined = sessionId;
    let receive: BusHandler | undefined;
    const publish = vi.fn();
    const events = new EventTarget();
    const win = Object.assign(events, {
        location: { pathname: mode === 'chat' ? '/chat' : '/' },
        __NEKO_MULTI_WINDOW__: mode !== 'web',
        nekoCrossWindowBus: {
            publish, subscribe(_: string, cb: BusHandler) { receive = cb; return () => { receive = undefined; }; },
        },
        setTimeout, clearTimeout,
        NekoYui15: { getLine: (id: number) => id === clip ? line : null },
        newUserIcebreaker: { getActiveSession: () => current ? { sessionId: current } : null },
    });
    const close = bindSeatCaptions({
        getCompactCaption: () => caption,
        setCompactCaption(value) { caption = value; return value; },
    }, win as unknown as Parameters<typeof bindSeatCaptions>[1]);
    return {
        publish, close, caption: () => caption,
        nextTurn(value: CompactCaption | null) { caption = value; },
        switchSession() { current = undefined; },
        arm(owner = sessionId) {
            const recording = { ...message, icebreaker: {
                ...message.icebreaker, seatSessionId: owner, seatClip: clip, nodeId: 'seat-' + clip, voiceKey: '0-' + clip,
            } };
            events.dispatchEvent(new CustomEvent('neko:yui15-seat-caption', { detail: { message: recording } }));
        },
        event(type: string, session = sessionId) {
            events.dispatchEvent(new CustomEvent(type, { detail: { sessionId: session } }));
        },
        update(index: number, extra = {}) {
            events.dispatchEvent(new CustomEvent('neko:yui15-seat-cue', {
                detail: { sessionId, messageId, clip, index, text: line.cues[index]?.[1] ?? '', ...extra },
            }));
        },
        receive(payload: unknown, senderRole: 'pet' | 'compact-chat' = 'pet') {
            receive?.({ topic: 'interpage', senderRole, payload });
        },
    };
}

it.each([25000, 45000])('times out from first playback after a %d ms switch delay', delay => {
    vi.useFakeTimers();
    const pet = scene('pet', 1604), chat = scene('chat', 1604);
    try {
        chat.arm();
        vi.advanceTimersByTime(delay);
        pet.update(0);
        chat.receive(pet.publish.mock.calls[0][1]);
        expect(chat.caption()?.text).toBe(line.cues[0][1]);
        vi.advanceTimersByTime(16000);
        pet.update(1);
        chat.receive(pet.publish.mock.calls[1][1]);
        expect(chat.caption()?.text).toBe(line.cues[1][1]);
        vi.advanceTimersByTime(14000);
        expect(chat.caption()).toBeNull();
    } finally { pet.close(); chat.close(); vi.useRealTimers(); }
});

it('rebinds a pending hiding caption to the rebuilt pet and ignores old playback', () => {
    const pet = scene('pet', 1604), chat = scene('chat', 1604);
    try {
        chat.arm();
        const rebuilt = sessionId + '-rebuilt';
        chat.arm(rebuilt);
        pet.update(0);
        const first = pet.publish.mock.calls[0][1];
        chat.receive(first);
        expect(chat.caption()).toBeNull();
        chat.receive({ ...first, sessionId: rebuilt });
        expect(chat.caption()?.text).toBe(line.cues[0][1]);
        chat.arm();
        chat.receive({ ...first, index: -1 });
        expect(chat.caption()?.text).toBe(line.cues[0][1]);
    } finally { pet.close(); chat.close(); }
});

it('expires an unplayed message and ignores late cues', () => {
    vi.useFakeTimers();
    const web = scene('web', 1601);
    try {
        web.arm();
        vi.advanceTimersByTime(60001);
        web.update(0);
        expect(web.caption()).toBeNull();
    } finally { web.close(); vi.useRealTimers(); }
});

it.each(['cleared', 'restored'])('accepts the first delayed cue after captions are %s during rollback', mode => {
    const web = scene('web', 1601);
    const previous = { turnId:'previous', segmentId:null, text:'Previous', isEnded:true, isTurnEnded:true };
    try {
        web.nextTurn(previous);
        web.arm();
        web.nextTurn(null);
        web.event('react-chat-window:messages-cleared');
        if (mode === 'restored') web.nextTurn({ ...previous, turnId:'restored' });
        web.event('neko-character-switch-settled');
        web.update(0);
        expect(web.caption()?.text).toBe(line.cues[0][1]);
    } finally { web.close(); }
});

it('advances on actual cue changes and gives up ownership on another caption', () => {
    const web = scene('web');
    try {
        web.arm();
        expect(web.caption()).toBeNull();
        web.update(0, { text: 'other message' });
        web.update(0, { sessionId: sessionId + '2' });
        expect(web.caption()).toBeNull();
        web.update(0);
        expect(web.caption()).toMatchObject({ text: line.cues[0][1], turnId: messageId });
        web.update(1);
        web.update(0);
        expect(web.caption()?.text).toBe(line.cues[1][1]);
        const ordinary = { turnId: 'new', segmentId: null, text: 'Next', isEnded: false, isTurnEnded: false };
        web.nextTurn(ordinary);
        web.update(2);
        web.update(-1);
        expect(web.caption()).toBe(ordinary);
        expect(web.publish).not.toHaveBeenCalled();
    } finally { web.close(); }
});

it('relays only offsets to the matching desktop recording and retires on stop', () => {
    const pet = scene('pet'), chat = scene('chat');
    try {
        chat.arm();
        pet.update(0);
        expect(pet.publish).toHaveBeenCalledExactlyOnceWith('interpage', {
            action: 'yui15_seat_cue', sessionId, messageId, clip, index: 0, start: 0, end: line.cues[0][1].toString().length,
        }, { targetScope: 'chat' });
        const first = pet.publish.mock.calls[0][1];
        chat.receive(first, 'compact-chat');
        chat.receive({ ...first, messageId: 'icebreaker-assistant-other' });
        chat.receive({ ...first, clip: 1601 });
        chat.receive({ ...first, start: -1 });
        expect(chat.caption()).toBeNull();
        chat.receive(first);
        expect(chat.caption()?.text).toBe(line.cues[0][1]);
        pet.switchSession();
        pet.update(1);
        expect(pet.publish).toHaveBeenCalledTimes(1);
        pet.update(-1);
        chat.receive(pet.publish.mock.calls[1][1]);
        chat.receive(first);
        expect(chat.caption()).toBeNull();
    } finally { pet.close(); chat.close(); }
});

it.each([
    [1601, 'neko:icebreaker-choice-selected'],
    [1604, 'neko:icebreaker-free-text-submitted'],
] as const)('keeps question %s during a long reply and releases it only on the matching answer', (id, action) => {
    vi.useFakeTimers();
    const pet = scene('pet', id), chat = scene('chat', id);
    try {
        chat.arm();
        pet.update(1);
        chat.receive(pet.publish.mock.calls[0][1]);
        const displayed = chat.caption();
        expect(displayed?.text).toBe(line.cues[1][1]);
        pet.update(1, { waiting: true });
        const hold = pet.publish.mock.calls[1][1];
        expect(hold).toHaveProperty('waiting', true);
        chat.receive(hold);
        vi.advanceTimersByTime(45000);
        chat.event(action, sessionId + 'another');
        expect(chat.caption()).toBe(displayed);
        chat.event(action);
        chat.receive(hold);
        expect(chat.caption()).toBeNull();
    } finally { pet.close(); chat.close(); vi.useRealTimers(); }
});

it.each(['neko-assistant-turn-start', 'neko:yui15-seat-end', 'neko:new-user-icebreaker-reset', 'pagehide'])(
    'retires an unfinished local question on %s', action => {
        const web = scene('web', 1601);
        try {
            web.arm();
            web.update(0, { waiting: true });
            expect(web.caption()?.text).toBe(line.cues[0][1]);
            web.event(action);
            web.update(1);
            expect(web.caption()).toBeNull();
        } finally { web.close(); }
    });
