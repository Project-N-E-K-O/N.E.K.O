// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { initBootstrapStateAndGeometry } from './bootstrap-state-and-geometry';
import { requireBinding } from './context';
import { FACE_TYPING_TOPIC, initFaceTypingRelay, isNekoFaceComposerInput } from './face-typing-relay';

function setup(role = 'chat') {
    const root = document.createElement('div');
    root.id = 'react-chat-window-root';
    const editor = document.createElement('textarea');
    editor.className = 'composer-input';
    root.append(editor);
    const listen = vi.fn();
    const publish = vi.fn();
    const dispatchEvent = vi.fn();
    const page = {
        dispatchEvent,
        document: { addEventListener: listen },
        nekoCrossWindowBus: { getRole: () => role, publish },
    };
    vi.stubGlobal('window', page);
    const host = initBootstrapStateAndGeometry();
    const state = requireBinding(host, 'state');
    initFaceTypingRelay();
    const input = listen.mock.calls.find(([type]) => type === 'input')![1] as EventListener;
    function edit(inputType = 'insertText', target: HTMLElement = editor, isTrusted = true) {
        const event = {
            target, isTrusted, inputType, type: 'input', isComposing: inputType === 'insertCompositionText',
            get data(): never { throw Error('input contents must stay local'); },
        } as unknown as InputEvent;
        input(event);
        return event;
    }
    return { root, editor, state, host, publish, edit, dispatchEvent };
}

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe('face typing relay', () => {
    it('shares the same content-free rule with the pet and keeps the original 200 ms limit', () => {
        const { editor, publish, edit } = setup();
        for (const key of ['value', 'textLength', 'selectionStart', 'selectionEnd']) {
            Object.defineProperty(editor, key, { get() { throw Error('must not inspect the draft'); } });
        }
        const time = vi.spyOn(Date, 'now').mockReturnValue(1000);
        expect(window.isNekoFaceComposerInput).toBe(isNekoFaceComposerInput);
        expect(window.isNekoFaceComposerInput?.(edit())).toBe(true);
        time.mockReturnValue(1199);
        edit();
        time.mockReturnValue(1200);
        expect(window.isNekoFaceComposerInput?.(edit('insertCompositionText'))).toBe(true);
        expect(publish.mock.calls).toEqual([
            [FACE_TYPING_TOPIC, { at: 1000, composer: true }, { targetScope: 'pet' }],
            [FACE_TYPING_TOPIC, { at: 1200, composer: true }, { targetScope: 'pet' }],
        ]);
    });

    it.each(['insertFromPaste', 'insertReplacementText', 'insertFromDrop', 'deleteContentBackward',
        'historyUndo', 'insertLineBreak', ''])('keeps %s as a plain typing hint', type => {
        const { publish, edit } = setup();
        edit(type);
        expect(publish.mock.calls[0][1]).toEqual({ at: expect.any(Number) });
    });

    it('excludes synthetic events, non-chat fields, disabled inputs, practice and theater', () => {
        const { root, editor, publish, edit } = setup();
        const event = edit();
        const eligible = () => isNekoFaceComposerInput(event);
        expect(isNekoFaceComposerInput(edit('insertText', editor, false))).toBe(false);
        const search = document.createElement('input');
        search.type = 'search';
        vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 250);
        edit('insertText', search);
        expect(publish.mock.calls[1][1]).toEqual({ at: expect.any(Number) });
        for (const attr of ['data-yui15-practice', 'data-yui15-step', 'data-theater-active']) {
            root.setAttribute(attr, 'true');
            expect(eligible()).toBe(false);
            root.removeAttribute(attr);
        }
        for (const attr of ['readonly', 'disabled']) {
            editor.setAttribute(attr, '');
            expect(eligible()).toBe(false);
            editor.removeAttribute(attr);
        }
        expect(eligible()).toBe(true);
        editor.remove();
        expect(eligible()).toBe(false);
    });

    it('does not signal an ordinary edit while another flow owns the composer', () => {
        const { state, host, edit } = setup();
        const event = edit();
        const eligible = () => isNekoFaceComposerInput(event);
        for (const field of ['audioMessageActive', 'homeTutorialInputLocked', 'homeTutorialInteractionLocked'] as const) {
            state[field] = true;
            expect(eligible()).toBe(false);
            state[field] = false;
        }
        state.viewProps = { theaterPresentation: { active: true } };
        expect(eligible()).toBe(false);
        state.viewProps = null;
        state.turnLifecycle = { turnId: 'reply', turnEnded: false, acceptStreaming: true };
        expect(eligible()).toBe(false);
        state.turnLifecycle = null;
        state.choicePrompt = { sessionId: 'seat', options: [] };
        expect(eligible()).toBe(false);
        state.choicePrompt = null;
        expect(eligible()).toBe(true);
        host.isVisitChatActive = () => true;
        expect(eligible()).toBe(false);
        host.isVisitChatActive = () => false;
        host.isCatLocalChatActive = () => true;
        expect(eligible()).toBe(false);
    });

    it('adds only an anonymous flag for a real edit during a candy question', () => {
        const { state, editor, publish, edit } = setup('compact-chat');
        const prompt = { sessionId: 'icebreaker-day1-candy-12', source: 'new_user_icebreaker',
            gameType: 'new_user_icebreaker', seatStage: 'question', options: [] };
        state.choicePrompt = prompt;
        editor.placeholder = '...';
        let time = 1000;
        vi.spyOn(Date, 'now').mockImplementation(() => time += 240);
        const eligible = window.isNekoFaceSeatInput!;
        expect(eligible(edit('insertCompositionText'))).toBe(false);
        editor.value = 'a';
        const event = edit('insertCompositionText');
        expect(eligible(event)).toBe(true);
        expect(isNekoFaceComposerInput(event)).toBe(false);
        expect(publish.mock.calls[1][1]).toEqual({ at: expect.any(Number), seat: true });
        // jsdom emulates :placeholder-shown through the public value getter.
        // Its true/false behavior was checked above. Isolate our own reads now.
        const matches = editor.matches.bind(editor);
        vi.spyOn(editor, 'matches').mockImplementation(sel =>
            sel === '[placeholder]:not(:placeholder-shown)' || matches(sel));
        for (const key of ['value', 'textLength', 'selectionStart', 'selectionEnd']) {
            Object.defineProperty(editor, key, { get() { throw Error('must not inspect the draft'); } });
        }
        expect(eligible(edit())).toBe(true);
        expect(eligible(edit('insertFromPaste'))).toBe(false);
        expect(eligible(edit('insertText', editor, false))).toBe(false);
        expect(eligible(edit('insertText', document.createElement('input')))).toBe(false);
        state.choicePrompt = { ...prompt, sessionId: 'icebreaker-day1-legacy' };
        expect(eligible(edit())).toBe(false);
        prompt.seatStage = 'waiting';
        state.choicePrompt = prompt;
        expect(eligible(edit())).toBe(false);
        expect(publish.mock.calls.slice(3).every(([, payload]) => Object.keys(payload).join() === 'at')).toBe(true);
    });

    it.each(['pet', 'compact-chat', 'full-chat'])('reports only story routing fields for %s edits, independent of face typing', role => {
        const { editor, state, host, edit, dispatchEvent, publish } = setup(role);
        const sessionId = 'icebreaker-yui15-10-default-' + 'a'.repeat(32);
        state.choicePrompt = {
            source: 'new_user_icebreaker', gameType: 'new_user_icebreaker', sessionId,
            options: [{ choice: 'A', label: 'First' }, { choice: 'B', label: 'Second' }],
            story: { day: 10, node: 'AB', turn: 3, mode: 'open', line: 'Question' },
        };
        host.getRevealedChoicePrompt = () => state.choicePrompt;
        for (const key of ['value', 'textLength', 'selectionStart', 'selectionEnd']) {
            Object.defineProperty(editor, key, { get() { throw Error('must not inspect the draft'); } });
        }
        vi.spyOn(Date, 'now').mockReturnValue(1000);
        for (const type of ['insertText', 'insertCompositionText', 'insertFromPaste', 'deleteContentBackward', 'historyUndo']) {
            edit(type);
        }
        expect(dispatchEvent).toHaveBeenCalledTimes(5);
        for (const [event] of dispatchEvent.mock.calls) {
            expect(event.type).toBe('neko:yui15-story-edit');
            expect(event.detail).toEqual({ sessionId, storyNode: 'AB', storyTurn: 3 });
        }
        // The regular 200ms face relay remains anonymous and independently throttled.
        if (role === 'pet') expect(publish).not.toHaveBeenCalled();
        else expect(publish).toHaveBeenCalledExactlyOnceWith(FACE_TYPING_TOPIC, { at: 1000 }, { targetScope: 'pet' });
    });

    it('works without any face engine or bus and ignores hidden, synthetic, non-story and ending edits', () => {
        const { root, editor, state, host, edit, dispatchEvent } = setup('pet');
        Reflect.deleteProperty(window, 'nekoCrossWindowBus');
        const sessionId = 'icebreaker-yui15-2-default-' + 'b'.repeat(32);
        const question = {
            source: 'new_user_icebreaker', sessionId, gameType: 'new_user_icebreaker',
            story: { day: 2, node: 'root', turn: 1, mode: 'open', line: 'Question' },
            options: [{ choice: 'A', label: 'First' }, { choice: 'B', label: 'Second' }],
        } as const;
        const prompt = { ...question, options: [...question.options] };
        state.choicePrompt = prompt;
        host.getRevealedChoicePrompt = () => null;
        edit();
        host.getRevealedChoicePrompt = () => state.choicePrompt;
        edit('insertText', editor, false);
        edit('insertText', document.createElement('textarea'));
        for (const attr of ['hidden', 'inert', 'data-yui15-practice', 'data-theater-active']) {
            root.setAttribute(attr, 'true');
            edit();
            root.removeAttribute(attr);
        }
        editor.readOnly = true;
        edit();
        editor.readOnly = false;
        for (const patch of [
            { sessionId: 'icebreaker-day1-candy-test' }, { source: 'galgame' },
            { story: { ...prompt.story, ending: true } }, { story: { ...prompt.story, turn: 0 } },
            { story: undefined }, { options: [] },
        ]) {
            state.choicePrompt = { ...prompt, ...patch };
            edit();
        }
        expect(dispatchEvent).not.toHaveBeenCalled();
        state.choicePrompt = prompt;
        edit();
        expect(dispatchEvent).toHaveBeenCalledTimes(1);
        expect(dispatchEvent.mock.calls[0][0].detail).toEqual({ sessionId, storyNode: 'root', storyTurn: 1 });
    });

    it('does not echo pet input across the bus', () => {
        const { publish, edit } = setup('pet');
        expect(window.isNekoFaceComposerInput?.(edit())).toBe(true);
        expect(publish).not.toHaveBeenCalled();
    });
});
