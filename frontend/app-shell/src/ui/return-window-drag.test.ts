import { afterEach, expect, it, vi } from 'vitest';
import type { UiRuntime } from './bootstrap-goodbye-and-toasts';
import { initReturnWindowDrag } from './return-window-drag';

afterEach(() => { vi.unstubAllGlobals(); });

it.each(['mousedown', 'touchstart'])('preserves the recall click on %s and restores normal drag', type => {
    // Stop at the native boundary instead of creating a drag window.
    const start = vi.fn(() => false);
    const lesson = { holdingRecall: true };
    vi.stubGlobal('window', Object.assign(new EventTarget(), {
        __NEKO_MULTI_WINDOW__: true, nekoPetDrag: { start }, NekoYui15: lesson,
    }));
    vi.stubGlobal('document', new EventTarget());
    const rt = {
        isNativeReturnBallDragDisabled: () => false,
        isIdleCat1PlaygroundActiveForReturnBallDesktopBridge: () => false,
        cleanupMultiWindowReturnBallDrag: vi.fn(),
        clearMultiWindowReturnBallDeferredWork: vi.fn(),
    } as unknown as UiRuntime;
    initReturnWindowDrag(rt);
    const button = Object.assign(new EventTarget(), {
        getAttribute: () => null, setAttribute: vi.fn(), removeAttribute: vi.fn(),
    });
    rt.ensureMultiWindowReturnBallDrag(button);
    const point = { screenX: 212, screenY: 310 };
    const press = () => button.dispatchEvent(Object.assign(new Event(type, { cancelable: true }), {
        ...point, button: 0, touches: [point],
    }));
    const click = vi.fn();
    button.addEventListener('click', click);
    expect(press()).toBe(true);
    expect(start).not.toHaveBeenCalled();
    expect(click).not.toHaveBeenCalled();
    expect(button.dispatchEvent(new Event('click', { cancelable: true }))).toBe(true);
    expect(click).toHaveBeenCalledTimes(1);

    lesson.holdingRecall = false;
    press();
    expect(start).toHaveBeenCalledExactlyOnceWith(point.screenX, point.screenY);
});
