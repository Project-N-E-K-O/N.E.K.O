import { afterEach, describe, expect, it, vi } from 'vitest';
import { initBootstrapStateAndGeometry } from './bootstrap-state-and-geometry';
import { requireBinding } from './context';
import { initGeometryAndMessages } from './geometry-and-messages';
import { initMessageBundleActionsAndPrompts } from './message-bundle-actions-and-prompts';
import { initCrossWindowBroadcastAndBridge } from '../interpage/cross-window-broadcast-and-bridge';
import type { InterpageRuntime } from '../interpage/bootstrap-resources-and-model-reload';

const source = 'new_user_icebreaker';
const option = { choice: 'B', label: '可以坐', sessionId: 'day-one' };
const base = { gameType: source, sessionId: 'day-one', options: [option] };
const question = { ...base, seatStage: 'question' };
const waiting = { ...base, options: [], seatStage: 'waiting' };

function createHost(pathname = '/') {
    const send = vi.fn();
    const typed = vi.fn();
    const page = {
        location: { pathname }, appState: { isSwitchingCatgirl: false },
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
        send, typed, state, host, page, dispatch: page.dispatchEvent, appState: page.appState,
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
    it.each(['/', '/chat', '/chat_full'])('keeps an attachment-only answer out of waiting on %s', path => {
        const c = createHost(path);
        c.ask(question);
        const current = c.reveal();
        expect(current?.options).toEqual([option]);
        const submit = requireBinding(c.host, 'handleComposerSubmit');
        const attach = requireBinding(c.host, 'setComposerAttachments');
        const image = { id: 'local', url: 'blob:fixture', alt: 'preview' };
        attach([image]);
        c.dispatch.mockClear();
        for (const text of ['', '  \n\t']) {
            const result = submit({ text, submitMethod: 'button' });
            expect(c.reveal()).toBe(current);
            expect(result).toBe(false);
            expect(c.state.composerAttachments).toEqual([image]);
            expect(c.state.pendingRollbackDrafts).toEqual({});
            expect(c.typed).not.toHaveBeenCalled();
            expect(c.dispatch).not.toHaveBeenCalled();
            expect(c.send).not.toHaveBeenCalled();
        }
        attach([]);
        c.submit();
        expect(c.typed).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ text: '小云朵' }));
        expect(c.reveal()).toBeNull();
    });

    it.each(['/', '/chat', '/chat_full'])('returns a typed seat answer to the draft during a local switch on %s', path => {
        vi.useFakeTimers();
        const c = createHost(path);
        c.ask(question);
        const current = c.reveal();
        c.appState.isSwitchingCatgirl = true;
        c.dispatch.mockClear();
        const text = '  小云朵  ';
        const result = requireBinding(c.host, 'handleComposerSubmit')({ text, submitMethod: 'enter' });
        expect(c.reveal()).toBe(current);
        expect(result).toBe(false);
        expect(c.typed).not.toHaveBeenCalled();
        expect(c.dispatch).not.toHaveBeenCalled();
        expect(c.send).not.toHaveBeenCalled();
        vi.advanceTimersByTime(0);
        expect(c.state.rollbackDraft).toBe(text);
        expect(c.state.pendingRollbackDrafts).toEqual({});
        c.appState.isSwitchingCatgirl = false;
        c.submit();
        expect(c.typed).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ text: '小云朵' }));
    });

    it.each(['/', '/chat', '/chat_full'])('accepts a restored recording only once on %s', path => {
        const c = createHost(path);
        const append = requireBinding(c.host, 'appendMessage');
        const line = (id: string, owner: string) => ({
            id, role: 'assistant' as const, status: 'sent' as const,
            blocks: [{ type: 'text' as const, text: '藏在哪里呢？' }],
            icebreaker: { source, seatSessionId: 'icebreaker-day1-candy-' + owner, seatClip: 1604 }
        });
        const id = 'icebreaker-assistant-1798400000000-abc123';
        const first = append(line(id, 'first'));
        expect(append(line(id, 'rebuilt'))).toBe(first);
        expect(c.state.messages).toHaveLength(1);
        append(line(id + '-different', 'another'));
        expect(c.state.messages).toHaveLength(2);
    });

    it('does not apply the seat switch guard to a legacy icebreaker or ordinary chat', () => {
        const c = createHost();
        c.appState.isSwitchingCatgirl = true;
        c.ask(base);
        c.submit();
        expect(c.typed).toHaveBeenCalledOnce();
        expect(c.state.choicePrompt).toBeNull();
        c.submit();
        expect(c.send).toHaveBeenCalledOnce();
    });

    it('still accepts an attachment-only ordinary chat after the seat closes', () => {
        const c = createHost();
        c.ask(question);
        requireBinding(c.host, 'setComposerAttachments')([{ id: 'local', url: 'blob:fixture', alt: '' }]);
        expect(c.clear(question.sessionId)).toBe(true);
        requireBinding(c.host, 'handleComposerSubmit')({ text: '', submitMethod: 'button' });
        expect(c.send).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ text: '', submitMethod: 'button' }));
        expect(c.typed).not.toHaveBeenCalled();
    });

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

    it.each(['/chat', '/chat_full'])('only restores the matching draft rejected by the pet on %s', path => {
        vi.useFakeTimers();
        const c = createHost(path);
        const send = vi.fn();
        Object.assign(c.page, {
            reactChatWindowHost: { appendMessage: vi.fn(), setIcebreakerChoicePrompt: c.ask, openWindow: vi.fn() },
            nekoElectronIcebreakerBridge: { send },
        });
        const rt = {
            yuiGuideInterpageResources: { setTimeout, clearTimeout }, isStandaloneChatPage: () => true,
            isDuplicateMessage: () => false, getCurrentCharacterName: () => 'fixture',
        } as unknown as InterpageRuntime;
        initCrossWindowBroadcastAndBridge(rt);
        c.page.appInterpage.postIcebreakerFreeTextSubmitted.mockImplementation(rt.postIcebreakerFreeTextSubmitted);
        c.ask(question);
        c.submit();
        expect(send).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
            action: 'icebreaker_free_text_submitted', sessionId: question.sessionId, text: '小云朵',
        }));
        const retryRequestId = send.mock.calls[0][0].requestId;
        expect(c.reveal()).toBeNull();
        rt.handleIcebreakerBridgeData({ action: 'icebreaker_set_choice_prompt', lanlan_name: 'fixture',
            prompt: { ...question, retryRequestId } });
        vi.runOnlyPendingTimers();
        expect(c.state.rollbackDraft).toBe('小云朵');
        expect(c.reveal()?.options).toEqual([option]);
        expect(c.state.pendingRollbackDrafts).toEqual({});
        expect(c.typed).toHaveBeenCalledOnce();
        expect(c.send).not.toHaveBeenCalled();
    });

    it.each(['/chat', '/chat_full'])('recovers a draft across a local and pet rollback on %s', path => {
        for (const petFirst of [false, true]) {
            const c = createHost(path);
            c.ask(question);
            c.submit();
            const retryRequestId = c.typed.mock.calls[0][0].requestId;
            const snapshot = requireBinding(c.host, 'captureSwitchSnapshot')();
            expect(JSON.stringify(snapshot)).not.toContain('小云朵');
            requireBinding(c.host, 'clearMessages')();
            expect(c.state.pendingRollbackDrafts).toEqual({});
            if (petFirst) {
                c.ask({ ...question, retryRequestId });
                // The end of playback republishes the question before local restore.
                c.ask({ ...question, revealDelayMs: 0 });
            }
            expect(c.state.rollbackDraft).toBe('');
            requireBinding(c.host, 'restoreSwitchSnapshot')(snapshot);
            if (!petFirst) c.ask({ ...question, retryRequestId });
            expect(c.state.rollbackDraft).toBe('小云朵');
            expect(c.state.pendingRollbackDrafts).toEqual({});
            expect(c.reveal()?.options).toEqual([option]);
            expect(c.typed).toHaveBeenCalledOnce();
            expect(c.send).not.toHaveBeenCalled();
        }
    });

    it.each(['assistant', 'ordinary', 'other seat', 'failed', 'accepted'])(
        'checks which answer landed during rollback with a new %s message', mode => {
            const c = createHost('/chat');
            const sessionId = 'icebreaker-day1-candy-original';
            c.ask({ ...question, sessionId });
            c.submit();
            const retryRequestId = c.typed.mock.calls[0][0].requestId;
            const snapshot = requireBinding(c.host, 'captureSwitchSnapshot')();
            requireBinding(c.host, 'clearMessages')();
            const message = {
                id: 'incoming', role: mode === 'assistant' ? 'assistant' as const : 'user' as const,
                blocks: [{ type: 'text' as const, text: 'message' }],
                status: mode === 'failed' ? 'failed' as const : 'sent' as const,
                icebreaker: mode === 'ordinary' ? undefined : {
                    source, seatSessionId: mode === 'other seat' ? 'icebreaker-day1-candy-elsewhere' : sessionId,
                },
            };
            requireBinding(c.host, 'appendMessage')(message);
            expect(c.state.messages).toHaveLength(1);
            requireBinding(c.host, 'restoreSwitchSnapshot')(snapshot);
            c.ask({ ...question, sessionId, retryRequestId });
            expect(c.state.rollbackDraft).toBe(mode === 'accepted' ? '' : '小云朵');
            expect(c.state.pendingRollbackDrafts).toEqual({});
            expect(c.send).not.toHaveBeenCalled();
        });

    it.each(['retired', 'replaced', 'newer', 'accepted', 'stale'])('discards a switched seat draft when %s', mode => {
        const c = createHost('/chat');
        const sessionId = 'icebreaker-day1-candy-draft';
        c.ask({ ...question, sessionId });
        c.submit();
        const id = c.typed.mock.calls[0][0].requestId;
        const snapshot = requireBinding(c.host, 'captureSwitchSnapshot')();
        requireBinding(c.host, 'clearMessages')();
        if (mode === 'retired') c.clear(sessionId);
        if (mode === 'replaced') c.ask({ ...question, sessionId: 'next' });
        if (mode === 'newer') c.state.rollbackDraft = 'new draft';
        if (mode === 'accepted') c.ask({ ...waiting, sessionId });
        requireBinding(c.host, 'restoreSwitchSnapshot')(snapshot);
        if (mode !== 'replaced') c.ask({ ...question, sessionId, retryRequestId: mode === 'stale' ? 'old' : id });
        expect(c.state.rollbackDraft).toBe(mode === 'newer' ? 'new draft' : '');
        expect(c.state.pendingRollbackDrafts).toEqual({});
        expect(c.send).not.toHaveBeenCalled();
    });

    it.each(['other', 'stale', 'accepted', 'clear', 'newer'])('drops an obsolete draft on %s', mode => {
        const c = createHost('/chat');
        c.ask(question);
        c.submit();
        const id = c.typed.mock.calls[0][0].requestId;
        if (mode === 'accepted') c.ask(waiting);
        if (mode === 'clear') c.clear(question.sessionId);
        if (mode === 'newer') c.state.rollbackDraft = '别的内容';
        c.ask({ ...question, sessionId: mode === 'other' ? 'next' : question.sessionId,
            retryRequestId: mode === 'stale' ? 'wrong' : id });
        expect(c.state.rollbackDraft).toBe(mode === 'newer' ? '别的内容' : '');
        expect(c.state.pendingRollbackDrafts).toEqual({});
        expect(c.send).not.toHaveBeenCalled();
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
