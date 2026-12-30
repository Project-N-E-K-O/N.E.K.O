import { afterEach, describe, expect, it, vi } from 'vitest';
import { initBootstrapStateAndGeometry } from './bootstrap-state-and-geometry';
import { requireBinding } from './context';
import { initGeometryAndMessages } from './geometry-and-messages';
import type { ChoicePrompt, StoryNode } from './host-contracts';
import { initMessageBundleActionsAndPrompts } from './message-bundle-actions-and-prompts';
import { initCrossWindowBroadcastAndBridge } from '../interpage/cross-window-broadcast-and-bridge';
import type { InterpageRuntime } from '../interpage/bootstrap-resources-and-model-reload';

const source = 'new_user_icebreaker';
const sessionId = 'icebreaker-yui15-2-a-' + '1'.repeat(32);
function prompt(node: StoryNode = 'root'): ChoicePrompt {
    return {
        gameType: source, sessionId, revealDelayMs: 0,
        story: { day: 2, node, line: node === 'root' ? '' : 'What next?', mode: node === 'root' ? 'fold' : 'open' },
        options: [{ choice: 'A', label: 'First' }, { choice: 'B', label: 'Second' }],
    };
}

function setup(pathname = '/') {
    vi.useFakeTimers();
    const typed = vi.fn(), chosen = vi.fn(), ordinary = vi.fn(), collapse = vi.fn();
    const doc = Object.assign(new EventTarget(), { visibilityState: 'visible' });
    const win = Object.assign(new EventTarget(), {
        location: { pathname }, document: doc, setTimeout, clearTimeout,
        nekoChatWindow: { requestAutoCollapseAfterEnter: collapse },
        appInterpage: { postIcebreakerChoiceSelected: chosen, postIcebreakerFreeTextSubmitted: typed },
    });
    vi.stubGlobal('window', win);
    const host = initBootstrapStateAndGeometry();
    initGeometryAndMessages(win);
    initMessageBundleActionsAndPrompts(win);
    const overlay = { hidden: false };
    host.getOverlay = () => overlay as HTMLElement;
    host.getCurrentChatSurfaceMode = () => pathname === '/chat_full' ? 'full' : 'compact';
    host.renderWindow = vi.fn();
    const state = requireBinding(host, 'state');
    state.onComposerSubmit = ordinary;
    const localChoice = vi.fn(), localText = vi.fn();
    win.addEventListener('neko:icebreaker-choice-selected', e => localChoice((e as CustomEvent).detail));
    win.addEventListener('neko:icebreaker-free-text-submitted', e => localText((e as CustomEvent).detail));
    const choose = (option: ChoicePrompt['options'][number]) => requireBinding(host, 'handleChoiceSelect')(option, source);
    const submit = (storyNode?: StoryNode) => requireBinding(host, 'handleComposerSubmit')({
        text: ' test ', submitMethod: 'enter', ...(storyNode ? { sessionId, storyNode } : {}),
    });
    return { win, doc, overlay, host, state, typed, chosen, ordinary, collapse, localChoice, localText, choose, submit,
        ask: requireBinding(host, 'setIcebreakerChoicePrompt'), reveal: requireBinding(host, 'getRevealedChoicePrompt'),
        clear: requireBinding(host, 'clearIcebreakerChoicePrompt') };
}

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe('story prompt on the ordinary composer', () => {
    it.each(['/', '/chat', '/chat_full'])('preserves node, options and story at %s without accepting late turns', path => {
        const c = setup(path);
        const initial = prompt();
        c.ask(initial);
        const first = c.reveal()!;
        expect(first.story).toEqual(initial.story);
        expect(first.story).not.toBe(initial.story);
        const snapshot = requireBinding(c.host, 'captureSwitchSnapshot')();
        expect(snapshot.choicePrompt).toEqual(first);
        expect(snapshot.choicePrompt?.story).not.toBe(first.story);
        expect(first.options[0]).toMatchObject({ sessionId, storyNode: 'root' });
        c.choose(first.options[0]);
        c.choose(first.options[1]);
        expect(c.localChoice).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sessionId, storyNode: 'root', choice: 'A' }));
        expect(c.chosen.mock.calls).toEqual(c.localChoice.mock.calls);
        c.ask(initial);
        expect(c.reveal()).toBeNull();
        expect(c.submit('root')).toBe(false);
        vi.runOnlyPendingTimers();
        expect(c.state.rollbackDraft).toBe(' test ');
        expect(c.typed).not.toHaveBeenCalled();
        c.ask(prompt('A'));
        c.choose(first.options[1]);
        c.choose({ choice: 'dismiss', label: 'Close', sessionId, storyNode: 'root' });
        c.choose({ ...c.reveal()!.options[0], sessionId: 'other' });
        expect(c.chosen).toHaveBeenCalledOnce();
        expect(c.submit('root')).toBe(false);
        vi.runOnlyPendingTimers();
        expect(c.state.rollbackDraft).toBe(' test ');
        c.submit('A');
        expect(c.localText).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sessionId, storyNode: 'A', text: ' test ' }));
        expect(c.typed.mock.calls).toEqual(c.localText.mock.calls);
        expect(c.collapse).not.toHaveBeenCalled();
        expect(c.submit()).toBe(false);
        vi.runOnlyPendingTimers();
        expect(c.state.rollbackDraft).toBe(' test ');
        c.ask(prompt('B'));
        c.ask(prompt('BA'));
        expect(c.reveal()).toBeNull();
        c.ask(prompt('AB'));
        c.choose(c.reveal()!.options[1]);
        expect(c.chosen).toHaveBeenLastCalledWith(expect.objectContaining({ sessionId, storyNode: 'AB', choice: 'B' }));
        expect(c.ordinary).not.toHaveBeenCalled();
        expect(c.clear(sessionId)).toBe(true);
        expect(c.submit('AB')).toBe(false);
        vi.runOnlyPendingTimers();
        expect(c.state.rollbackDraft).toBe(' test ');
        c.submit();
        expect(c.ordinary).toHaveBeenCalledOnce();
    });

    it('isolates repeated turns of the same node, including its final reply', () => {
        const c = setup();
        const turn = (number: number, line = 'same') => ({
            ...prompt(), story: { ...prompt().story!, turn: number, line },
        });
        for (const n of [0, -1, 1.5, Infinity]) c.ask(turn(n));
        expect(c.reveal()).toBeNull();
        c.ask(turn(1));
        const stale = c.reveal()!.options[0];
        expect(stale.storyTurn).toBe(1);
        c.submit();
        expect(c.typed).toHaveBeenCalledWith(expect.objectContaining({ storyNode: 'root', storyTurn: 1 }));
        c.ask(turn(1, 'different'));
        expect(c.reveal()).toBeNull();
        c.ask(turn(2));
        expect(c.reveal()?.story?.turn).toBe(2);
        c.win.dispatchEvent(new CustomEvent('neko:yui15-story-mounted',
            { detail: { sessionId, storyNode: 'root', turn: 1, ok: false } }));
        c.choose(stale);
        c.choose({ ...stale, choice: 'dismiss' });
        expect(c.chosen).not.toHaveBeenCalled();
        expect(requireBinding(c.host, 'handleComposerSubmit')({
            sessionId, storyNode: 'root', storyTurn: 1, text: 'late edit',
        })).toBe(false);
        vi.advanceTimersByTime(0);
        expect(c.state.rollbackDraft).toBe('late edit');
        c.choose(c.reveal()!.options[0]);
        expect(c.chosen).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ storyNode: 'root', storyTurn: 2 }));
        c.ask(turn(1, 'old answer'));
        const end = (n: number) => ({
            ...prompt(), seatStage: 'waiting', options: [], story: { ...turn(n).story, ending: true, mode: 'open' as const },
        });
        c.ask(end(2));
        expect(c.reveal()).toBeNull();
        c.ask(end(3));
        expect(c.reveal()?.story).toMatchObject({ turn: 3, ending: true });
        c.choose({ ...stale, choice: 'dismiss', storyTurn: 3 });
        expect(c.chosen).toHaveBeenLastCalledWith(expect.objectContaining({ choice: 'dismiss', storyTurn: 3 }));
    });

    it('returns an unhandled reply to its composer only for the live session and request', () => {
        const c = setup();
        c.ask(prompt());
        c.submit('root');
        const retryRequestId = c.typed.mock.calls[0][0].requestId;
        expect(c.clear('other', { retryRequestId })).toBe(false);
        expect(c.clear(sessionId, { retryRequestId: 'stale' })).toBe(false);
        expect(c.state.rollbackDraft).toBe('');
        expect(c.clear(sessionId, { retryRequestId })).toBe(true);
        expect(c.state.rollbackDraft).toBe(' test ');
        expect(c.clear(sessionId, { retryRequestId })).toBe(false);
        expect(Object.keys(c.state.pendingRollbackDrafts)).toHaveLength(0);
        expect(c.ordinary).not.toHaveBeenCalled();
    });

    it('never rolls back an accepted answer or replaces a newer early draft', () => {
        const c = setup();
        c.ask(prompt());
        c.submit();
        const old = c.typed.mock.calls[0][0].requestId;
        c.ask(prompt('B'));
        expect(c.clear(sessionId, { retryRequestId: old })).toBe(false);
        expect(Object.keys(c.state.pendingRollbackDrafts)).toHaveLength(0);
        c.submit('B');
        const retryRequestId = c.typed.mock.calls[1][0].requestId;
        expect(requireBinding(c.host, 'handleComposerSubmit')({ text: 'second draft' })).toBe(false);
        vi.runOnlyPendingTimers();
        expect(c.clear(sessionId, { retryRequestId })).toBe(true);
        expect(c.state.rollbackDraft).toBe('second draft');
        expect(Object.keys(c.state.pendingRollbackDrafts)).toHaveLength(0);
    });

    it.each(['X', 'Enter'])('presents one closing line without options and yields on %s', action => {
        const c = setup('/chat');
        const ending = {
            ...prompt(), story: { ...prompt().story!, line: 'The complete closing line', mode: 'open' as const, ending: true },
            seatStage: 'waiting', options: [],
        };
        c.ask(ending);
        expect(c.state.choicePrompt).toBeNull();
        c.ask(prompt());
        c.ask(ending);
        expect(c.reveal()?.options).toHaveLength(2);
        c.submit('root');
        c.ask({ ...ending, story: { ...ending.story, node: 'B' as const } });
        expect(c.reveal()).toBeNull();
        c.ask(ending);
        expect(c.reveal()).toMatchObject({ source, gameType: source, sessionId, story: ending.story,
            seatStage: 'waiting', options: [], revealAt: 0 });
        expect(Object.keys(c.state.pendingRollbackDrafts)).toHaveLength(0);
        c.ask({ ...ending, story: { ...ending.story, line: 'stale' } });
        c.ask(prompt('A'));
        expect(c.reveal()?.story?.line).toBe(ending.story.line);
        if (action === 'Enter') {
            const enter = requireBinding(c.host, 'handleComposerSubmit');
            const payload = { sessionId, storyNode: 'root' as const, storyEnding: true, text: 'editor keeps this' };
            expect(enter({ ...payload, sessionId: 'stale' })).toBe(false);
            expect(c.chosen).not.toHaveBeenCalled();
            expect(enter(payload)).toBe(false);
            expect(enter(payload)).toBe(false);
            expect(c.state.rollbackDraft).toBe('');
        } else c.choose({ choice: 'dismiss', label: 'Close', sessionId, storyNode: 'root' });
        expect(c.state.choicePrompt).toBeNull();
        expect(c.chosen).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ choice: 'dismiss', storyNode: 'root' }));
        expect(c.ordinary).not.toHaveBeenCalled();
        expect(c.typed).toHaveBeenCalledOnce();
        expect(c.clear('other')).toBe(false);
        expect(c.submit()).toBe(false);
        vi.advanceTimersByTime(0);
        expect(c.state.rollbackDraft).toBe(' test ');
        expect(c.ordinary).not.toHaveBeenCalled();
        expect(c.clear(sessionId)).toBe(true);
        c.submit();
        expect(c.ordinary).toHaveBeenCalledOnce();
    });

    it.each(['/', '/chat', '/chat_full'])('keeps blank text from consuming a story on %s', path => {
        const c = setup(path);
        c.ask(prompt());
        const current = c.reveal();
        expect(current?.options).toHaveLength(2);
        for (const text of ['', '  \n\t']) {
            expect(requireBinding(c.host, 'handleComposerSubmit')({
                text, sessionId, storyNode: 'root', submitMethod: 'enter',
            })).toBe(false);
            expect(c.reveal()).toBe(current);
            expect(c.localText).not.toHaveBeenCalled();
            expect(c.typed).not.toHaveBeenCalled();
            expect(c.ordinary).not.toHaveBeenCalled();
        }
        c.choose(current!.options[0]);
        expect(c.localChoice).toHaveBeenCalledOnce();
        expect(c.chosen.mock.calls).toEqual(c.localChoice.mock.calls);
    });

    it.each(['/', '/chat', '/chat_full'])('lets an attachment stay with the ordinary composer on %s', path => {
        const c = setup(path);
        c.ask(prompt());
        requireBinding(c.host, 'setComposerAttachments')([{ id: 'local', url: 'blob:fixture', alt: '' }]);
        expect(c.state.choicePrompt).toBeNull();
        expect(c.state.composerAttachments).toHaveLength(1);
        expect(c.chosen).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ choice: 'dismiss' }));
        expect(requireBinding(c.host, 'handleComposerSubmit')({ text: '', submitMethod: 'button' })).toBe(false);
        expect(c.localText).not.toHaveBeenCalled();
        expect(c.ordinary).not.toHaveBeenCalled();
        expect(c.state.composerAttachments).toHaveLength(1);
        expect(c.submit()).toBe(false);
        vi.advanceTimersByTime(0);
        expect(c.state.rollbackDraft).toBe(' test ');
        expect(c.state.composerAttachments).toHaveLength(1);
        expect(c.clear(sessionId)).toBe(true);
        c.submit();
        expect(c.ordinary).toHaveBeenCalledOnce();
        expect(c.typed).not.toHaveBeenCalled();
    });

    it('rejects the last painted frame after the overlay becomes hidden', () => {
        const c = setup('/chat');
        c.ask(prompt());
        c.overlay.hidden = true;
        expect(c.submit('root')).toBe(false);
        vi.runOnlyPendingTimers();
        expect(c.state.rollbackDraft).toBe(' test ');
        expect(c.chosen).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ choice: 'dismiss' }));
        expect(c.typed).not.toHaveBeenCalled();
        expect(c.ordinary).not.toHaveBeenCalled();
    });

    it('reopens the same choices for a new free-text answer, not the retained IPC replay', () => {
        const c = setup();
        c.ask(prompt());
        c.submit();
        c.ask(prompt());
        expect(c.reveal()).toBeNull();
        const next = prompt();
        next.story!.line = 'A new answer';
        c.ask(next);
        expect(c.reveal()?.story).toEqual(next.story);
        c.choose(c.reveal()!.options[0]);
        expect(c.chosen).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sessionId, storyNode: 'root', choice: 'A' }));
    });

    it('releases on X exactly once, ignoring a replay and a switch rollback', () => {
        const c = setup();
        c.ask(prompt());
        const snapshot = requireBinding(c.host, 'captureSwitchSnapshot')();
        c.choose({ choice: 'dismiss', label: 'Close' });
        c.ask(prompt());
        requireBinding(c.host, 'restoreSwitchSnapshot')(snapshot);
        expect(c.reveal()).toBeNull();
        c.win.dispatchEvent(new Event('react-chat-window:closed'));
        expect(c.chosen).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sessionId, storyNode: 'root', choice: 'dismiss' }));
        vi.advanceTimersByTime(2799);
        expect(c.submit()).toBe(false);
        vi.advanceTimersByTime(1);
        expect(c.ordinary).not.toHaveBeenCalled();
        expect(c.state.rollbackDraft).toBe(' test ');
        c.submit();
        expect(c.ordinary).toHaveBeenCalledOnce();
    });

    it('never carries a closing session into another character or the next live story', () => {
        const c = setup();
        c.ask(prompt());
        c.choose({ choice: 'dismiss', label: 'Close' });
        Object.assign(c.win, { appState: { lanlan_name: 'another' } });
        c.submit();
        expect(c.ordinary).toHaveBeenCalledOnce();
        const newId = sessionId.slice(0, -1) + '2';
        const newerId = sessionId.slice(0, -1) + '3';
        c.ask({ ...prompt(), sessionId: newId });
        c.choose({ choice: 'dismiss', label: 'Close' });
        c.ask({ ...prompt(), sessionId: newerId });
        expect(c.clear(newId)).toBe(false);
        c.submit();
        expect(c.typed).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sessionId: newerId }));
    });

    it('never starts a wait on the new owner when switching completes before cleanup', () => {
        const c = setup();
        Object.assign(c.win, { appState: { lanlan_name: 'prior' } });
        c.ask(prompt());
        Object.assign(c.win, { appState: { lanlan_name: 'next' } });
        c.win.dispatchEvent(new Event('neko-character-switch-settled'));
        c.submit();
        expect(c.ordinary).toHaveBeenCalledOnce();
        expect(c.typed).not.toHaveBeenCalled();
    });

    it('honours only the matching failed React draft / IME check without a second dismiss', () => {
        const c = setup();
        const reject = (storyNode: StoryNode) => c.win.dispatchEvent(new CustomEvent('neko:yui15-story-mounted',
            { detail: { sessionId, storyNode, ok: false } }));
        c.ask(prompt());
        reject('B');
        expect(c.reveal()?.story?.node).toBe('root');
        reject('root');
        expect(c.state.choicePrompt).toBeNull();
        expect(c.chosen).not.toHaveBeenCalled();
        c.submit();
        expect(c.ordinary).toHaveBeenCalledOnce();
    });

    it.each(['react-chat-window:closed', 'react-chat-window:chat-surface-mode-change', 'neko-character-switch-settled',
        'pagehide', 'visibilitychange'])('cancels the local waiting state on %s', event => {
        const c = setup();
        c.ask(prompt());
        c.submit();
        if (event === 'visibilitychange') {
            c.doc.visibilityState = 'hidden';
            c.doc.dispatchEvent(new Event(event));
        } else c.win.dispatchEvent(new Event(event));
        expect(c.chosen).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sessionId, storyNode: 'root', choice: 'dismiss' }));
        expect(c.state.choicePrompt).toBeNull();
    });

    it('ignores an inactive chat renderer even after a delayed replay', () => {
        const c = setup('/chat_full');
        c.overlay.hidden = true;
        c.ask(prompt());
        c.overlay.hidden = false;
        c.ask(prompt());
        c.ask(prompt('B'));
        expect(c.state.choicePrompt).toBeNull();
        expect(c.chosen).not.toHaveBeenCalled();
        c.submit();
        expect(c.ordinary).toHaveBeenCalledOnce();
    });
});

it('relays prompt, history, button and text without opening either hidden renderer', async () => {
    const c = setup('/chat');
    const appendMessage = vi.fn(() => true), openWindow = vi.fn(), send = vi.fn();
    const caption = vi.fn();
    c.win.addEventListener('neko-compact-caption-update', caption);
    Object.assign(c.win, {
        reactChatWindowHost: { appendMessage, openWindow, isMounted: () => true,
            setIcebreakerChoicePrompt: c.ask, clearIcebreakerChoicePrompt: c.clear },
        nekoElectronIcebreakerBridge: { send },
    });
    const rt = {
        yuiGuideInterpageResources: { setTimeout, clearTimeout },
        isStandaloneChatPage: () => true,
        isDuplicateMessage: () => false,
        getCurrentCharacterName: () => 'fixture',
    } as unknown as InterpageRuntime;
    initCrossWindowBroadcastAndBridge(rt);
    Object.assign(c.win.appInterpage, {
        postIcebreakerChoiceSelected: rt.postIcebreakerChoiceSelected,
        postIcebreakerFreeTextSubmitted: rt.postIcebreakerFreeTextSubmitted,
    });
    const set = (node: StoryNode) => {
        rt.handleIcebreakerBridgeData({ action: 'icebreaker_set_choice_prompt', lanlan_name: 'fixture', prompt: prompt(node) });
        vi.runOnlyPendingTimers();
    };
    set('root');
    c.choose(c.reveal()!.options[1]);
    set('B');
    c.submit();
    for (const handoff of [false, true]) {
        rt.handleIcebreakerBridgeData({ action: 'icebreaker_append_chat_message', lanlan_name: 'fixture',
            message: { id: handoff ? 'end' : 'question', role: 'assistant', blocks: [{ type: 'text', text: 'Story line' }],
                icebreaker: { source, storySessionId: sessionId, storyNode: 'B', handoff } } });
    }
    await vi.runAllTimersAsync();
    expect(appendMessage).toHaveBeenCalledTimes(2);
    expect(caption).not.toHaveBeenCalled();
    expect(openWindow).not.toHaveBeenCalled();
    expect(send).toHaveBeenNthCalledWith(1, expect.objectContaining({ action: 'icebreaker_choice_selected', storyNode: 'root', sessionId }));
    expect(send).toHaveBeenNthCalledWith(2, expect.objectContaining({ action: 'icebreaker_free_text_submitted', storyNode: 'B', sessionId }));
    rt.handleIcebreakerBridgeData({ action: 'icebreaker_clear_choice_prompt', lanlan_name: 'fixture',
        sessionId, retryRequestId: send.mock.calls[1][0].requestId });
    vi.runOnlyPendingTimers();
    expect(c.state.choicePrompt).toBeNull();
    expect(c.state.rollbackDraft).toBe(' test ');
    expect(openWindow).not.toHaveBeenCalled();
    rt.handleIcebreakerBridgeData({ action: 'icebreaker_set_choice_prompt', lanlan_name: 'fixture',
        prompt: { gameType: source, sessionId: 'legacy', options: prompt().options } });
    vi.runOnlyPendingTimers();
    expect(openWindow).toHaveBeenCalledOnce();
    rt.handleIcebreakerBridgeData({ action: 'icebreaker_append_chat_message', lanlan_name: 'fixture',
        message: { id: 'legacy', role: 'assistant', blocks: [{ type: 'text', text: 'Legacy line' }] } });
    await vi.runAllTimersAsync();
    expect(caption).toHaveBeenCalledOnce();
});
