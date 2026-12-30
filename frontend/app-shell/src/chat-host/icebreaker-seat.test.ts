import { afterEach, describe, expect, it, vi } from 'vitest';
import { initBootstrapStateAndGeometry } from './bootstrap-state-and-geometry';
import { requireBinding } from './context';
import { initGeometryAndMessages } from './geometry-and-messages';
import { initMessageBundleActionsAndPrompts } from './message-bundle-actions-and-prompts';

const source = 'new_user_icebreaker';
const option = { choice: 'B', label: '可以坐', sessionId: 'day-one' };
const base = { gameType: source, sessionId: 'day-one', options: [option] };
const question = { ...base, seatStage: 'question' };
const waiting = { ...base, options: [], seatStage: 'waiting' };

function createHost() {
    const send = vi.fn();
    const typed = vi.fn();
    const page = {
        setTimeout, clearTimeout, dispatchEvent: vi.fn(),
        appInterpage: { postIcebreakerFreeTextSubmitted: typed },
    };
    vi.stubGlobal('window', page);
    const host = initBootstrapStateAndGeometry();
    initGeometryAndMessages(page);
    initMessageBundleActionsAndPrompts(page);
    host.renderWindow = vi.fn();
    const state = requireBinding(host, 'state');
    state.onComposerSubmit = send;
    return {
        send, typed, state, host,
        ask: requireBinding(host, 'setIcebreakerChoicePrompt'),
        clear: requireBinding(host, 'clearIcebreakerChoicePrompt'),
        reveal: requireBinding(host, 'getRevealedChoicePrompt'),
        choose: () => requireBinding(host, 'handleChoiceSelect')(option, source),
        submit: () => requireBinding(host, 'handleComposerSubmit')({ text: '小云朵', submitMethod: 'enter' }),
    };
}

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe('Day one seat input across the pet/compact IPC boundary', () => {
    it.each(['option', 'typed', 'rebuilt'])('keeps an early answer as a draft after %s', mode => {
        vi.useFakeTimers();
        const chat = createHost();
        if (mode === 'rebuilt') {
            chat.ask(waiting);
        } else {
            chat.ask(question);
            if (mode === 'option') chat.choose();
            else chat.submit();
        }
        chat.typed.mockClear();
        expect(chat.reveal()).toBeNull();
        expect(chat.submit()).toBe(false);
        vi.runOnlyPendingTimers();
        expect(chat.state.rollbackDraft).toBe('小云朵');
        expect(Object.keys(chat.state.pendingRollbackDrafts)).toHaveLength(0);
        chat.ask(question);
        expect(chat.reveal()?.sessionId).toBe('day-one');
        expect(chat.typed).not.toHaveBeenCalled();
        chat.submit();
        expect(chat.typed).toHaveBeenCalledOnce();
        expect(chat.state.rollbackDraft).toBe('');
        expect(chat.send).not.toHaveBeenCalled();
    });

    it('does not restore a retired seat when a switch fails after clearing the chat', () => {
        const chat = createHost();
        const sessionId = 'icebreaker-day1-candy-previous';
        const stale = { ...waiting, sessionId };
        chat.ask(stale);
        const snapshot = requireBinding(chat.host, 'captureSwitchSnapshot')();
        expect(snapshot.choicePrompt).toMatchObject({ sessionId, seatStage: 'waiting' });
        requireBinding(chat.host, 'clearMessages')();
        expect(chat.state.choicePrompt).toBeNull();
        chat.clear(sessionId);
        requireBinding(chat.host, 'restoreSwitchSnapshot')(snapshot);
        expect(chat.state.choicePrompt).toBeNull();
        chat.ask(stale);
        chat.submit();
        expect(chat.send).toHaveBeenCalledOnce();
        expect(chat.typed).not.toHaveBeenCalled();
    });

    it('keeps a live seat when only a different session was cleared during rollback', () => {
        const chat = createHost();
        const sessionId = 'icebreaker-day1-candy-live';
        chat.ask({ ...question, sessionId });
        const snapshot = requireBinding(chat.host, 'captureSwitchSnapshot')();
        requireBinding(chat.host, 'clearMessages')();
        chat.clear('icebreaker-day1-candy-previous');
        requireBinding(chat.host, 'restoreSwitchSnapshot')(snapshot);
        expect(chat.reveal()?.sessionId).toBe(sessionId);
        chat.submit();
        expect(chat.typed).toHaveBeenCalledOnce();
        expect(chat.send).not.toHaveBeenCalled();
    });

    it('clears on an interruption of the same session and allows an ordinary send', () => {
        const chat = createHost();
        chat.ask(waiting);
        expect(chat.clear('other')).toBe(false);
        expect(chat.clear('day-one')).toBe(true);
        chat.submit();
        expect(chat.send).toHaveBeenCalledOnce();
        expect(chat.typed).not.toHaveBeenCalled();
    });

    it('does not reserve the composer for legacy scenes, hints or malformed empty prompts', () => {
        const chat = createHost();
        const legacy = { ...base, day1SeatHint: 'reply' as const };
        chat.ask(legacy);
        chat.choose();
        chat.ask({ ...base, options: [] });
        chat.ask({ ...waiting, gameType: 'other' });
        expect(chat.state.choicePrompt).toBeNull();
        chat.submit();
        expect(chat.send).toHaveBeenCalledOnce();
    });
});
