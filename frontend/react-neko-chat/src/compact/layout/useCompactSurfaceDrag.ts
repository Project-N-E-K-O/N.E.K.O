import {
  useEffect,
  useRef,
  useCallback,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import type { CompactYarnFold } from '../fold/compactYarnFold';

// 在毛线球、右边圆钮或玻璃空白处按下后，指针移动超过此像素阈值即视为「拖动聊天条」，
// 而不是「点一下」。与宿主 surface 拖拽的 CLICK_THRESHOLD(5px) 量级一致。
const COMPACT_INPUT_TOOL_ORIGIN_DRAG_THRESHOLD = 6;

export function useCompactSurfaceDrag(compactYarnFoldRef: React.RefObject<CompactYarnFold>) {
  // compact surface 控件（毛线球、右边圆钮、玻璃空白处）的「按住拖动对话框」手势追踪。
  const compactToolOriginDragRef = useRef<{
    pointerId: number;
    pointerType: string;
    startClientX: number;
    startClientY: number;
    startScreenX: number;
    startScreenY: number;
    moved: boolean;
    hostDragEnded?: boolean;
    primeEnded?: boolean;
    lastForwardedClientX?: number;
    lastForwardedClientY?: number;
    lastForwardedScreenX?: number;
    lastForwardedScreenY?: number;
    captureTarget: Element | null;
    // 同一次按下冒泡到外层时 nativeEvent 相同；任务栏松手丢失 pointerup 后的新按下是另一个事件。
    nativeEvent?: Event;
  } | null>(null);
  const compactToolOriginDocumentCleanupRef = useRef<(() => void) | null>(null);
  // 专用于「拖动聊天条后吞掉补发 click」的标志：拖完松手时浏览器补发的那一下不能算成点了圆钮或毛线球。
  const compactToolOriginSuppressClickRef = useRef(false);

  // ── compact surface 控件「按住拖动对话框」手势 ────────────────────────────
  // 在 toggle / fan 中心 / 毛球 / 胶囊按下后移动超阈值 → 把 surface
  // 拖拽交给宿主（web: app-react-chat-window / Electron: preload-chat-react.js）经
  // neko:compact-surface-drag-grab 接管。
  // 点按（无移动）语义保持原样：toggle 展开/关闭，fan 原点收起，毛球折叠，胶囊进入 input，
  // textarea、input 与 contenteditable 正常聚焦/选择。文本编辑控件中的指针移动始终留给光标与文本选择，
  // 不能被父层冒泡的 pointer 事件重新解释为窗口拖拽。
  // 用 compactToolOriginSuppressClickRef 抑制拖动后补发的 click。
  const clearCompactToolOriginDocumentListeners = useCallback(() => {
    const cleanup = compactToolOriginDocumentCleanupRef.current;
    compactToolOriginDocumentCleanupRef.current = null;
    cleanup?.();
  }, []);

  const dispatchCompactToolOriginDragMove = useCallback((event: Pick<PointerEvent, 'pointerId' | 'clientX' | 'clientY' | 'screenX' | 'screenY'>) => {
    const state = compactToolOriginDragRef.current;
    if (!state || state.pointerId !== event.pointerId || !state.moved || state.hostDragEnded) return false;
    if (state.lastForwardedClientX === event.clientX && state.lastForwardedClientY === event.clientY) {
      return false;
    }
    state.lastForwardedClientX = event.clientX;
    state.lastForwardedClientY = event.clientY;
    state.lastForwardedScreenX = event.screenX;
    state.lastForwardedScreenY = event.screenY;
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-move', {
      detail: {
        pointerId: state.pointerId,
        clientX: event.clientX,
        clientY: event.clientY,
        screenX: event.screenX,
        screenY: event.screenY,
      },
    }));
    return true;
  }, []);

  const dispatchCompactToolOriginDragEnd = useCallback((
    event: Pick<PointerEvent, 'pointerId' | 'clientX' | 'clientY' | 'screenX' | 'screenY'>,
    reason?: string,
  ) => {
    const state = compactToolOriginDragRef.current;
    if (!state || state.pointerId !== event.pointerId || !state.moved || state.hostDragEnded) return false;
    state.hostDragEnded = true;
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-end', {
      detail: {
        pointerId: state.pointerId,
        clientX: event.clientX,
        clientY: event.clientY,
        screenX: event.screenX,
        screenY: event.screenY,
        reason: reason || 'pointerend',
      },
    }));
    return true;
  }, []);

  const updateCompactToolOriginDragFromPointer = useCallback((event: Pick<PointerEvent, 'pointerId' | 'clientX' | 'clientY' | 'screenX' | 'screenY'>) => {
    const state = compactToolOriginDragRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    if (state.moved) {
      dispatchCompactToolOriginDragMove(event);
      return;
    }
    const dx = event.clientX - state.startClientX;
    const dy = event.clientY - state.startClientY;
    if (Math.hypot(dx, dy) < COMPACT_INPUT_TOOL_ORIGIN_DRAG_THRESHOLD) return;
    state.moved = true;
    state.lastForwardedClientX = event.clientX;
    state.lastForwardedClientY = event.clientY;
    state.lastForwardedScreenX = event.screenX;
    state.lastForwardedScreenY = event.screenY;
    // 吞掉本次指针序列随后补发的 click，避免拖完误触发 toggle 展开 / 工具按钮。
    // 一直 armed 到那次 click 被消费（或下次按下清零）——不能用定时器，慢速拖拽
    // 往往远超任何固定时长，定时器会在 release click 之前清掉、导致拖完圆钮被误开关。
    compactToolOriginSuppressClickRef.current = true;
    // 把 surface 拖拽交给宿主，锚点用按下点（而非当前点），同时带上当前点。
    // Wayland 下宿主优先用 renderer client delta，避免 screenX/screenY 在合成器下不可靠。
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-grab', {
      detail: {
        pointerId: state.pointerId,
        clientX: state.startClientX,
        clientY: state.startClientY,
        screenX: state.startScreenX,
        screenY: state.startScreenY,
        currentClientX: event.clientX,
        currentClientY: event.clientY,
        currentScreenX: event.screenX,
        currentScreenY: event.screenY,
      },
    }));
  }, [dispatchCompactToolOriginDragMove]);

  const dispatchCompactToolOriginDragPrime = useCallback((event: ReactPointerEvent) => {
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-prime', {
      detail: {
        pointerId: event.pointerId,
        clientX: event.clientX,
        clientY: event.clientY,
        screenX: event.screenX,
        screenY: event.screenY,
      },
    }));
  }, []);

  const dispatchCompactToolOriginDragPrimeEnd = useCallback((pointerId: number) => {
    window.dispatchEvent(new CustomEvent('neko:compact-surface-drag-prime-end', {
      detail: { pointerId },
    }));
  }, []);

  const finishCompactToolOriginDragFromPointer = useCallback((
    event: Pick<PointerEvent, 'pointerId' | 'clientX' | 'clientY' | 'screenX' | 'screenY'> & { type?: string },
  ) => {
    const state = compactToolOriginDragRef.current;
    if (!state || state.pointerId !== event.pointerId) return;
    // 松手不一定落回球上（拖出去松、被挡住）：在这里也把条里的球松开，不然一直捏扁、动画也停不下来
    compactYarnFoldRef.current?.press(false);
    dispatchCompactToolOriginDragEnd(event, event.type);
    if (!state.primeEnded) {
      state.primeEnded = true;
      dispatchCompactToolOriginDragPrimeEnd(state.pointerId);
    }
    const captureTarget = state.captureTarget;
    compactToolOriginDragRef.current = null;
    clearCompactToolOriginDocumentListeners();
    if (captureTarget && typeof captureTarget.releasePointerCapture === 'function') {
      try {
        if (captureTarget.hasPointerCapture?.(event.pointerId)) {
          captureTarget.releasePointerCapture(event.pointerId);
        }
      } catch (_) {}
    }
    // 无移动 = 点按：toggle 交给自身 onClick；fan 原点已由 onPointerDownCapture 收起。这里不再处理。
  }, [
    clearCompactToolOriginDocumentListeners,
    dispatchCompactToolOriginDragEnd,
    dispatchCompactToolOriginDragPrimeEnd,
  ]);

  const cancelCompactToolOriginDrag = useCallback((
    reason: string,
    point?: Partial<Pick<PointerEvent, 'clientX' | 'clientY' | 'screenX' | 'screenY'>>,
  ) => {
    // 任务栏上松手（pointerup 到不了窗口）、被新的按下替掉、卸载：条里的球也松开
    const state = compactToolOriginDragRef.current;
    if (!state) {
      compactYarnFoldRef.current?.press(false);
      clearCompactToolOriginDocumentListeners();
      return;
    }
    finishCompactToolOriginDragFromPointer({
      type: reason,
      pointerId: state.pointerId,
      clientX: point?.clientX ?? state.lastForwardedClientX ?? state.startClientX,
      clientY: point?.clientY ?? state.lastForwardedClientY ?? state.startClientY,
      screenX: point?.screenX ?? state.lastForwardedScreenX ?? state.startScreenX,
      screenY: point?.screenY ?? state.lastForwardedScreenY ?? state.startScreenY,
    });
  }, [clearCompactToolOriginDocumentListeners, finishCompactToolOriginDragFromPointer]);

  const beginCompactToolOriginDrag = useCallback((event: ReactPointerEvent) => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    const eventTarget = event.target instanceof Element ? event.target : null;
    if (eventTarget?.closest('textarea, input, [contenteditable]:not([contenteditable="false"])')) return;
    // 附件那一行在玻璃里：在缩略图上按下、横着滑是翻看附件（触屏尤其如此），不是拖动聊天条
    if (eventTarget?.closest('.composer-attachment-viewport')) return;
    const existing = compactToolOriginDragRef.current;
    // 毛线球和外壳都会收到同一次按下。任务栏上松手时 pointerup 到不了窗口，
    // 鼠标 pointerId 仍是上一次的，必须把新的按下当成新拖动，否则第一下会被吞掉。
    if (existing && existing.pointerId === event.pointerId && existing.nativeEvent === event.nativeEvent) return;
    if (existing) {
      cancelCompactToolOriginDrag(existing.pointerId === event.pointerId ? 'lost-pointerup' : 'replaced');
    } else {
      clearCompactToolOriginDocumentListeners();
    }
    // 每次新的原点按下都清掉可能残留的抑制标志（上一次拖拽若没补发 click 会留下 true），
    // 保证本次点按/拖拽自洁——抑制只靠「拖动置位 + click 消费 / 下次按下清零」，不再用定时器。
    compactToolOriginSuppressClickRef.current = false;
    const captureTarget = event.target instanceof Element
      ? event.target
      : (event.currentTarget instanceof Element ? event.currentTarget : null);
    try {
      captureTarget?.setPointerCapture?.(event.pointerId);
    } catch (_) {}
    dispatchCompactToolOriginDragPrime(event);
    compactToolOriginDragRef.current = {
      pointerId: event.pointerId,
      pointerType: event.pointerType,
      startClientX: event.clientX,
      startClientY: event.clientY,
      startScreenX: event.screenX,
      startScreenY: event.screenY,
      moved: false,
      captureTarget,
      nativeEvent: event.nativeEvent,
    };
    const pointerId = event.pointerId;
    const handleDocumentPointerMove = (nativeEvent: PointerEvent) => {
      if (nativeEvent.pointerId !== pointerId) return;
      // 窗口外松手可能漏掉 pointerup。鼠标回来时已没有按键，不能再转发拖动。
      if (nativeEvent.pointerType === 'mouse' && nativeEvent.buttons === 0) {
        cancelCompactToolOriginDrag('buttons-release', nativeEvent);
        return;
      }
      updateCompactToolOriginDragFromPointer(nativeEvent);
    };
    const handleDocumentPointerEnd = (nativeEvent: PointerEvent) => {
      if (nativeEvent.pointerId !== pointerId) return;
      finishCompactToolOriginDragFromPointer(nativeEvent);
    };
    // 同窗跨屏后可能只有宿主收到松手，能拿到页面坐标时优先用它。
    const handleDesktopRelease = (event?: Event) => {
      const drag = compactToolOriginDragRef.current;
      if (!drag?.moved || drag.hostDragEnded) return;
      const point = (event as CustomEvent<{ clientX?: number; clientY?: number }> | undefined)?.detail;
      cancelCompactToolOriginDrag('desktop-release',
        Number.isFinite(point?.clientX) && Number.isFinite(point?.clientY) ? point : undefined);
    };
    // 独立窗口可能在 React 越过拖动阈值前就接管。只认 dragging 从 true 到 false 的变化。
    let desktopDragging = false;
    const handleDesktopLayout = (event: Event) => {
      const dragging = (event as CustomEvent<{ dragging?: boolean } | null>).detail?.dragging;
      if (typeof dragging !== 'boolean') return;
      if (desktopDragging && !dragging) handleDesktopRelease();
      desktopDragging = dragging;
    };
    const handleWindowBlur = () => {
      // 网页切到其他标签页可能再也收不到松手。桌面跨屏也会失焦，仍由宿主结束拖动。
      if (desktopDragging || document.body.classList.contains('electron-chat-window')) return;
      const drag = compactToolOriginDragRef.current;
      if (drag?.moved && !drag.hostDragEnded) cancelCompactToolOriginDrag('window-blur');
    };
    window.addEventListener('blur', handleWindowBlur);
    window.addEventListener('neko:same-window-chat-host-drag-release', handleDesktopRelease);
    window.addEventListener('neko:desktop-compact-layout-change', handleDesktopLayout);
    document.addEventListener('pointermove', handleDocumentPointerMove, true);
    document.addEventListener('pointerup', handleDocumentPointerEnd, true);
    document.addEventListener('pointercancel', handleDocumentPointerEnd, true);
    compactToolOriginDocumentCleanupRef.current = () => {
      window.removeEventListener('blur', handleWindowBlur);
      window.removeEventListener('neko:same-window-chat-host-drag-release', handleDesktopRelease);
      window.removeEventListener('neko:desktop-compact-layout-change', handleDesktopLayout);
      document.removeEventListener('pointermove', handleDocumentPointerMove, true);
      document.removeEventListener('pointerup', handleDocumentPointerEnd, true);
      document.removeEventListener('pointercancel', handleDocumentPointerEnd, true);
    };
  }, [
    cancelCompactToolOriginDrag,
    clearCompactToolOriginDocumentListeners,
    dispatchCompactToolOriginDragPrime,
    finishCompactToolOriginDragFromPointer,
    updateCompactToolOriginDragFromPointer,
  ]);

  const updateCompactToolOriginDrag = useCallback((event: ReactPointerEvent) => {
    updateCompactToolOriginDragFromPointer(event.nativeEvent);
  }, [updateCompactToolOriginDragFromPointer]);

  const endCompactToolOriginDrag = useCallback((event: ReactPointerEvent) => {
    finishCompactToolOriginDragFromPointer(event.nativeEvent);
  }, [finishCompactToolOriginDragFromPointer]);

  const suppressCompactToolOriginClickAfterDrag = useCallback((event: ReactMouseEvent) => {
    if (!compactToolOriginSuppressClickRef.current) return;
    compactToolOriginSuppressClickRef.current = false;
    event.preventDefault();
    event.stopPropagation();
  }, []);

  useEffect(() => () => {
    cancelCompactToolOriginDrag('unmount');
  }, [cancelCompactToolOriginDrag]);

  return {
    compactToolOriginDragRef,
    compactToolOriginSuppressClickRef,
    beginCompactToolOriginDrag,
    updateCompactToolOriginDrag,
    endCompactToolOriginDrag,
    suppressCompactToolOriginClickAfterDrag,
  };
}
