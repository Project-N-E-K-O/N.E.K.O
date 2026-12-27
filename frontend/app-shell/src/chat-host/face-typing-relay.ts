// 表情层（static/live2d/face）只在主窗口运行；桌面版的输入框在单独的聊天窗口（/chat）。
// 这里在聊天窗口里把「正在输入」经跨窗口总线发给主窗口，让角色进入倾听。只发信号，不带文字内容；限频。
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

export function initFaceTypingRelay(): void {
    if (typeof window === 'undefined' || !window.document) return;
    let last = 0;
    window.document.addEventListener('input', (event) => {
        const bus = (window as unknown as { nekoCrossWindowBus?: TypingBus }).nekoCrossWindowBus;
        if (!bus || typeof bus.publish !== 'function') return;
        if (typeof bus.getRole === 'function' && bus.getRole() === 'pet') return;   // 主窗口自己的输入框由表情层直接听
        if (!isTextInput(event.target)) return;
        const now = Date.now();
        if (now - last < MIN_GAP_MS) return;
        last = now;
        try { bus.publish(FACE_TYPING_TOPIC, { at: now }, { targetScope: 'pet' }); } catch (_) { /* 总线不可用时什么都不做 */ }
    }, true);
}
