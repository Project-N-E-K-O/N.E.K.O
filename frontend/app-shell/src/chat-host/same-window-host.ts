/**
 * frontend/app-shell/src/chat-host/same-window-host.ts
 * 毛线球和聊天条同窗（桌面版 Windows、macOS）。
 *
 * 桌面版把这个聊天页叠在形象所在的透明窗上，页面所在的视图只贴着条或球（视图太大会挡住点形象）。
 * 收起时视图缩到球那么大，气泡打开前撑大，展开时撑回原来那条的大小；视图的原点一变，页面坐标就跟着变。
 * 桌面端在同一个任务里同步派发 neko:same-window-chat-view-shift（detail.dx、detail.dy 是页面坐标要加的量），
 * 这里把本页按像素摆的元素（收起后的球、气泡、展开时钉着的替身球）挪回原来的屏幕位置，看上去一动不动。
 * 条的位置由桌面端排版（CSS 变量）管，不在这里挪。
 * 桌面端也可以让视图固定成整个工作区：那时上面这些时候视图原点都不变，拖球、桌面端挪球改用这个事件，
 * 球直接在本页里挪。对这里是一样的：dx、dy 是多少就挪多少。
 *
 * 只在 chat.html 里加载；网页版和其他桌面平台没有这个事件，这里什么都不做。
 * Classic global script, loaded after minimized-message-preview.js and before resize-drag-and-api.js.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { getChatHostContext, requireBinding } from './context';

function getDefaultWindow(): any {
    if (typeof window !== 'undefined') return window;
    return globalThis as any;
}

function getDefaultDocument(targetWindow: any): any {
    if (targetWindow && targetWindow.document) return targetWindow.document;
    if (typeof document !== 'undefined') return document;
    return null;
}

export function initSameWindowHost(targetWindow?: any, targetDocument?: any): void {
    const window: any = targetWindow || getDefaultWindow();
    const document: any = targetDocument || getDefaultDocument(window);
    const I = getChatHostContext(window);
    var VIEW_SHIFT_EVENT = 'neko:same-window-chat-view-shift';

    function isSameWindow() {
        if (typeof I.isSameWindowChatHost === 'function') return !!I.isSameWindowChatHost();
        if (I.surfaceProtocol && typeof I.surfaceProtocol.isSameWindowHost === 'function') {
            return !!I.surfaceProtocol.isSameWindowHost();
        }
        return false;
    }

    function readZoomFactor(detail: any) {
        var explicit = detail && Number(detail.zoomFactor);
        if (Number.isFinite(explicit) && explicit > 0) return Math.max(0.25, Math.min(5, explicit));
        var geo = typeof I.getSurfaceGeometry === 'function'
            ? I.getSurfaceGeometry()
            : (I.surfaceProtocol && typeof I.surfaceProtocol.getGeometry === 'function'
                ? I.surfaceProtocol.getGeometry()
                : null);
        const z = Number(geo?.zoomFactor);
        return Number.isFinite(z) && z > 0 ? Math.max(0.25, Math.min(5, z)) : 1;
    }

    function shiftInlinePosition(el: any, dx: any, dy: any) {
        if (!el || !el.style) return;
        var left = parseFloat(el.style.left);
        var top = parseFloat(el.style.top);
        if (Number.isFinite(left)) el.style.left = (left + dx) + 'px';
        if (Number.isFinite(top)) el.style.top = (top + dy) + 'px';
    }

    I.applySameWindowViewShift = function applySameWindowViewShift(dx: any, dy: any) {
        if (!Number.isFinite(dx) || !Number.isFinite(dy) || (!dx && !dy)) return;
        var shell = typeof I.getShell === 'function' ? I.getShell() : null;
        if (shell && shell.classList.contains('is-minimized')) shiftInlinePosition(shell, dx, dy);
        var frames = document.querySelectorAll('.neko-minimized-message-frame, .react-chat-minimized-ghost');
        for (var i = 0; i < frames.length; i++) shiftInlinePosition(frames[i], dx, dy);
        if (I.compactUnfoldFrom && Number.isFinite(I.compactUnfoldFrom.x) && Number.isFinite(I.compactUnfoldFrom.y)) {
            I.compactUnfoldFrom = Object.assign({}, I.compactUnfoldFrom, {
                x: I.compactUnfoldFrom.x + dx,
                y: I.compactUnfoldFrom.y + dy
            });
        }
    };

    window.addEventListener(VIEW_SHIFT_EVENT, function (event: any) {
        if (!isSameWindow()) return;
        var detail = event && event.detail;
        if (!detail) return;
        var zoomFactor = readZoomFactor(detail);
        requireBinding(I, 'applySameWindowViewShift')(Number(detail.dx) / zoomFactor, Number(detail.dy) / zoomFactor);
    });
}
