// 表情层（static/live2d/face）只在主窗口运行；桌面版的输入框在单独的聊天窗口（/chat）。
// 这里在聊天窗口里把「正在输入」经跨窗口总线发给主窗口，让角色进入倾听。只发信号，不带文字内容；限频。
import { getChatHostContext } from './context';

export const FACE_TYPING_TOPIC = 'neko-face-typing';
const MIN_GAP_MS = 200;   // 要明显小于表情引擎判「停顿」的 0.6 秒（CFG.listen.pauseGap），否则匀速打字也会被当成停下

interface TypingBus {
    publish(topic: string, payload: unknown, options?: { targetScope?: string }): unknown;
    getRole?(): string;
}

function isTextInput(el: EventTarget | null): boolean {
    const node = el as HTMLElement | null;
    if (!node || typeof node.tagName !== 'string') return false;
    if (node.tagName === 'TEXTAREA' || node.isContentEditable) return true;
    if (node.tagName !== 'INPUT') return false;
    const type = (node as HTMLInputElement).type || '';
    return type === '' || type === 'text' || type === 'search';
}

declare global {
    interface Window {
        isNekoFaceComposerInput?: typeof isNekoFaceComposerInput;
        isNekoFaceSeatInput?: typeof isNekoFaceSeatInput;
    }
}

// The story timer counts all real edits, including paste, undo and deletion.
// The face bridge only reacts to entering new text. Neither reads the draft.
function isComposerEdit(event: Event): event is Event & { target: HTMLTextAreaElement } {
    if (event.type !== 'input' || event.isTrusted !== true) return false;
    const node = event.target as HTMLTextAreaElement | null;
    if (!node?.matches?.('#react-chat-window-root textarea.composer-input:enabled')
        || node.readOnly || node.closest('[data-yui15-practice], [data-yui15-step], [data-theater-active="true"]')) return false;

    return true;
}

function isTyping(event: Event): event is Event & { target: HTMLTextAreaElement } {
    const { inputType } = event as InputEvent;
    return (inputType === 'insertText' || inputType === 'insertCompositionText') && isComposerEdit(event);
}

function signalStoryEdit(event: Event): void {
    const host = getChatHostContext(window);
    if (!host.state?.choicePrompt?.story || !isComposerEdit(event) || event.target.closest('[hidden], [inert]')) return;
    const prompt = host.getRevealedChoicePrompt?.();
    const story = prompt?.story;
    if (!story || story.ending || prompt.source !== 'new_user_icebreaker' ||
        !prompt.sessionId.startsWith('icebreaker-yui15-') || prompt.options.length !== 2 ||
        !Number.isSafeInteger(story.turn) || !story.turn || story.turn < 1) return;
    window.dispatchEvent(new CustomEvent('neko:yui15-story-edit', {
        detail: { sessionId: prompt.sessionId, storyNode: story.node, storyTurn: story.turn },
    }));
}

// A question in the first meeting owns its own composer. The pet decides
// whether she is still waiting with her eyes closed. CSS is enough to exclude
// an IME cancellation, without looking at the draft or the input event data.
function isNekoFaceSeatInput(event: Event): boolean {
    if (!isTyping(event)) return false;
    const prompt = getChatHostContext(window).state?.choicePrompt;
    return prompt?.source === 'new_user_icebreaker' && prompt.gameType === 'new_user_icebreaker'
        && prompt.sessionId.startsWith('icebreaker-day1-candy-')
        && 'seatStage' in prompt && prompt.seatStage === 'question'
        && event.target.matches('[placeholder]:not(:placeholder-shown)');
}

export function isNekoFaceComposerInput(event: Event): boolean {
    if (!isTyping(event)) return false;
    const host = getChatHostContext(window);
    const state = host.state;
    return !!state && !state.homeTutorialInteractionLocked && !state.homeTutorialInputLocked
        && !state.choicePrompt && !state.audioMessageActive && !state._activeCompactGameSessionId
        && state.turnLifecycle?.turnEnded !== false && !state.viewProps?.theaterPresentation?.active
        && !host.getEffectiveComposerHidden?.() && !host.isHomeTutorialInteractionLocked?.()
        && !host.isVisitChatActive?.() && !host.isCatLocalChatActive?.();
}

export function initFaceTypingRelay(): void {
    if (typeof window === 'undefined' || !window.document) return;
    window.isNekoFaceComposerInput = isNekoFaceComposerInput;
    window.isNekoFaceSeatInput = isNekoFaceSeatInput;
    let last = 0;
    window.document.addEventListener('input', (event) => {
        // Also runs on the single-window home page, before the optional
        // face relay's pet exclusion and its animation-specific rate limit.
        signalStoryEdit(event);
        const bus = (window as unknown as { nekoCrossWindowBus?: TypingBus }).nekoCrossWindowBus;
        if (!bus || typeof bus.publish !== 'function') return;
        if (typeof bus.getRole === 'function' && bus.getRole() === 'pet') return;   // 主窗口自己的输入框由表情层直接听
        if (!isTextInput(event.target)) return;
        const now = Date.now();
        if (now - last < MIN_GAP_MS) return;
        last = now;
        const payload = isNekoFaceComposerInput(event) ? { at: now, composer: true }
            : isNekoFaceSeatInput(event) ? { at: now, seat: true } : { at: now };
        try { bus.publish(FACE_TYPING_TOPIC, payload, { targetScope: 'pet' }); } catch (_) { /* 总线不可用时什么都不做 */ }
    }, true);
}
