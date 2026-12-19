import {
  useState,
  useEffect,
  useRef,
  useCallback,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { getCompactHistoryVisibleCap } from '../layout/useCompactStackPlacement';
import { isDesktopCompactSurfaceLayoutActive } from '../layout/desktop-layout';

const COMPACT_HISTORY_HEIGHT_STORAGE_KEY = 'neko.reactChatWindow.compactHistorySlotHeight';
// compact 历史堆砌区（CompactExportHistoryPanel）顶部 resize bar 的高度上限钳位参数。
// 下限压到 ~1-2 个气泡以便节约屏幕；上限对齐 anchor 的 max-height（width*1.46 / 78% 视口），
// 避免拖超 anchor 二次截断产生「拖了没反应」的死区。默认（未拖动）公式仍是 width*1.18 / 63%。
const COMPACT_HISTORY_SLOT_MIN_HEIGHT = 120;
const COMPACT_HISTORY_SLOT_MAX_VIEWPORT_RATIO = 0.78;
const COMPACT_HISTORY_SLOT_DEFAULT_WIDTH_RATIO = 1.18;
const COMPACT_HISTORY_SLOT_DEFAULT_VIEWPORT_RATIO = 0.63;
// scroll 区上方的 bar(12px+margin) 与下方 controls(展开块 ≤44px) 的固定 chrome；
// 从 anchor max-height 里扣掉，避免拖到上限时 scroll 吃满 anchor、controls 溢出被裁成非交互。
const COMPACT_HISTORY_SLOT_CHROME_RESERVE = 72;
// 剧场记录多一行标题和「结束」：和 styles.css 里 .is-theater-history 按剩余空间封顶时扣的一致
const COMPACT_THEATER_HISTORY_CHROME_RESERVE = 84;

type CompactHistoryResizeState = {
  pointerId: number;
  startPointerY: number;
  startHeight: number;
  initialHeight: number;
  lastHeight: number;
  startedSlotHeight: number | null;
  heightChanged: boolean;
  limitStalled: boolean;
  captureTarget: Element | null;
};

function readPersistedCompactHistorySlotHeight(): number | null {
  if (typeof window === 'undefined') return null;
  try {
    const persisted = window.localStorage?.getItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY);
    if (persisted === null || persisted === undefined) return null;
    const value = Number(persisted);
    return Number.isFinite(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
}

function persistCompactHistorySlotHeight(value: number | null) {
  if (typeof window === 'undefined') return;
  try {
    if (value === null) {
      window.localStorage?.removeItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY);
    } else {
      window.localStorage?.setItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY, String(Math.round(value)));
    }
  } catch {
    // localStorage can be unavailable in restricted hosts; keep the in-memory state.
  }
}

// 历史区高度上限的基数：Electron 独立窗口用工作区高度（窗口可能只覆盖部分屏，不能用 innerHeight），
// 网页路径用视口高度。与 styles.css 里默认公式的 63vh / workarea*0.63 取同一基数。
function getCompactHistoryViewportBase(): number {
  if (typeof window === 'undefined') return 900;
  const desktopLayout = (window as typeof window & {
    __nekoDesktopCompactLayout?: { workArea?: { height?: number } | null } | null;
  }).__nekoDesktopCompactLayout;
  const workAreaHeight = Number(desktopLayout?.workArea?.height);
  if (isDesktopCompactSurfaceLayoutActive() && Number.isFinite(workAreaHeight) && workAreaHeight > 0) {
    return workAreaHeight;
  }
  return window.innerHeight || 900;
}

function getCompactHistoryResizePointerY(event: ReactPointerEvent<HTMLDivElement>): number {
  const screenY = Number(event.screenY);
  if (Number.isFinite(screenY)) {
    return screenY;
  }
  return event.clientY;
}

type CompactHistoryResizeOptions = {
  theaterActive: boolean;
  compactExportHistoryMounted: boolean;
  isCompactSurface: boolean;
  getCurrentCompactSurfaceWidth: () => number;
};

export function useCompactHistoryResize({
  theaterActive,
  compactExportHistoryMounted,
  isCompactSurface,
  getCurrentCompactSurfaceWidth,
}: CompactHistoryResizeOptions) {
  const [compactHistorySlotHeight, setCompactHistorySlotHeight] = useState<number | null>(readPersistedCompactHistorySlotHeight);
  const [compactHistoryResizeActive, setCompactHistoryResizeActive] = useState(false);
  const [compactHistoryResizeContentLocked, setCompactHistoryResizeContentLocked] = useState(false);
  const compactHistoryResizeStateRef = useRef<CompactHistoryResizeState | null>(null);

  const getCompactHistorySlotMaxHeight = useCallback(() => {
    const base = getCompactHistoryViewportBase();
    // 上限只受「屏幕可用高度」约束（去掉对话条宽度挂钩那条）；panel 里 scroll 上方有 bar、下方有 controls，
    // 先扣掉这部分非滚动 chrome，scroll 区才不会吃满 anchor 把 controls / 底部气泡顶出可视/可点区。
    const anchorMax = base * COMPACT_HISTORY_SLOT_MAX_VIEWPORT_RATIO;
    return Math.round(Math.max(
      COMPACT_HISTORY_SLOT_MIN_HEIGHT,
      anchorMax - COMPACT_HISTORY_SLOT_CHROME_RESERVE,
    ));
  }, []);

  const getClampedCompactHistorySlotHeight = useCallback((height: number) => (
    Math.round(Math.max(
      COMPACT_HISTORY_SLOT_MIN_HEIGHT,
      Math.min(height, getCompactHistorySlotMaxHeight()),
    ))
  ), [getCompactHistorySlotMaxHeight]);

  // 拖动时还要看样式表此刻按剩下的空间封到多高：不然拖到看不见的高度，往回拖会先空拖一段。
  // 只管拖动，不写进 slot 变量：条挪开以后要能恢复成原来的高度
  const getCompactHistoryDragMaxHeight = useCallback(() => Math.max(
    COMPACT_HISTORY_SLOT_MIN_HEIGHT,
    Math.min(
      getCompactHistorySlotMaxHeight(),
      getCompactHistoryVisibleCap() - (theaterActive ? COMPACT_THEATER_HISTORY_CHROME_RESERVE : COMPACT_HISTORY_SLOT_CHROME_RESERVE),
    ),
  ), [getCompactHistorySlotMaxHeight, theaterActive]);

  // 用户未拖动过时（slot 为 null），起拖高度取 styles.css 默认公式值（width*1.18 / 63%），
  // 保证拖动第一帧从当前可见高度连续起步、不跳变。
  const getCompactHistoryStartHeight = useCallback(() => {
    // 起拖基准必须是「当前可见高度」（按当前约束 clamp 后）。存量高度可能来自更大屏 / 更宽 surface，
    // 此时面板已被钳到 max、若用 stale 大值做基准，向下拖会出现「先拖一段没反应」的死区。
    if (compactHistorySlotHeight !== null) {
      return getClampedCompactHistorySlotHeight(compactHistorySlotHeight);
    }
    const surfaceWidth = getCurrentCompactSurfaceWidth();
    const base = getCompactHistoryViewportBase();
    return getClampedCompactHistorySlotHeight(Math.round(Math.min(
      surfaceWidth * COMPACT_HISTORY_SLOT_DEFAULT_WIDTH_RATIO,
      base * COMPACT_HISTORY_SLOT_DEFAULT_VIEWPORT_RATIO,
    )));
  }, [compactHistorySlotHeight, getClampedCompactHistorySlotHeight, getCurrentCompactSurfaceWidth]);

  const applyCompactHistorySlotHeightVar = useCallback((height: number | null) => {
    if (typeof document === 'undefined') return;
    // 内容布局高度锚定在「最大高度」上（scroll-content min-height 用它），缩小 slot 只裁剪可视窗口、
    // 不再让内容随 slot 收缩 reflow。max 只挂屏幕/工作区高度，会随视口变化，故每次 apply 一并刷新。
    document.documentElement.style.setProperty(
      '--compact-history-slot-max-height',
      `${getCompactHistorySlotMaxHeight()}px`,
    );
    if (height === null) {
      document.documentElement.style.removeProperty('--compact-history-slot-height');
    } else {
      document.documentElement.style.setProperty(
        '--compact-history-slot-height',
        `${getClampedCompactHistorySlotHeight(height)}px`,
      );
    }
    // CSS 变量变更不会自己通知宿主；让宿主重算 history 命中 rect / Electron 窗口 bounds / 鼠标穿透区。
    // 同时通知 panel：slot/max 已变，按 autoScrollToBottom 把可视窗口重新锚定到下端（卷帘从上往下收）。
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    }
  }, [getClampedCompactHistorySlotHeight, getCompactHistorySlotMaxHeight]);

  const dispatchCompactHistoryResizeRequest = useCallback((phase: 'start' | 'end' | 'cancel', options?: { keepCarrier?: boolean }) => {
    if (typeof window === 'undefined') return;
    window.dispatchEvent(new CustomEvent('neko:compact-history-resize-request', {
      detail: { phase, keepCarrier: options?.keepCarrier === true },
    }));
  }, []);

  const releaseCompactHistoryResizeCapture = useCallback((resizeState: CompactHistoryResizeState) => {
    const captureTarget = resizeState.captureTarget;
    if (captureTarget && typeof captureTarget.releasePointerCapture === 'function') {
      try {
        if (captureTarget.hasPointerCapture?.(resizeState.pointerId)) {
          captureTarget.releasePointerCapture(resizeState.pointerId);
        }
      } catch (_) {}
    }
  }, []);

  const cancelCompactHistoryResize = useCallback(() => {
    const resizeState = compactHistoryResizeStateRef.current;
    if (!resizeState) return;
    releaseCompactHistoryResizeCapture(resizeState);
    if (resizeState.heightChanged) {
      setCompactHistorySlotHeight(resizeState.startedSlotHeight);
      applyCompactHistorySlotHeightVar(resizeState.startedSlotHeight);
    }
    compactHistoryResizeStateRef.current = null;
    setCompactHistoryResizeActive(false);
    setCompactHistoryResizeContentLocked(false);
    dispatchCompactHistoryResizeRequest('cancel', { keepCarrier: resizeState.limitStalled });
  }, [applyCompactHistorySlotHeightVar, dispatchCompactHistoryResizeRequest, releaseCompactHistoryResizeCapture]);

  const finishCompactHistoryResize = useCallback((event?: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = compactHistoryResizeStateRef.current;
    if (!resizeState) return;
    if (event && resizeState.pointerId !== event.pointerId) return;
    const phase = event && event.type === 'pointercancel' ? 'cancel' : 'end';
    // 只在真正拖动过才落库：纯点击不该把响应式默认高度锁成固定像素值（否则之后视口/宽度变化不再响应）。
    if (phase !== 'cancel' && resizeState.heightChanged && resizeState.lastHeight !== resizeState.initialHeight) {
      persistCompactHistorySlotHeight(resizeState.lastHeight);
      setCompactHistorySlotHeight(resizeState.lastHeight);
    } else if (resizeState.heightChanged) {
      setCompactHistorySlotHeight(resizeState.startedSlotHeight);
      applyCompactHistorySlotHeightVar(resizeState.startedSlotHeight);
    }
    releaseCompactHistoryResizeCapture(resizeState);
    compactHistoryResizeStateRef.current = null;
    setCompactHistoryResizeActive(false);
    setCompactHistoryResizeContentLocked(false);
    dispatchCompactHistoryResizeRequest(phase, { keepCarrier: resizeState.limitStalled });
  }, [applyCompactHistorySlotHeightVar, dispatchCompactHistoryResizeRequest, releaseCompactHistoryResizeCapture]);

  const handleCompactHistoryResizePointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (!isCompactSurface) return;
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const startHeight = Math.min(getCompactHistoryStartHeight(), getCompactHistoryDragMaxHeight());
    compactHistoryResizeStateRef.current = {
      pointerId: event.pointerId,
      startPointerY: getCompactHistoryResizePointerY(event),
      startHeight,
      initialHeight: startHeight,
      lastHeight: getClampedCompactHistorySlotHeight(startHeight),
      startedSlotHeight: compactHistorySlotHeight,
      heightChanged: false,
      limitStalled: false,
      captureTarget: event.currentTarget,
    };
    setCompactHistoryResizeActive(true);
    setCompactHistoryResizeContentLocked(false);
    dispatchCompactHistoryResizeRequest('start');
    try {
      event.currentTarget.setPointerCapture?.(event.pointerId);
    } catch (_) {}
  }, [compactHistorySlotHeight, dispatchCompactHistoryResizeRequest, getClampedCompactHistorySlotHeight, getCompactHistoryDragMaxHeight, getCompactHistoryStartHeight, isCompactSurface]);

  const handleCompactHistoryResizePointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = compactHistoryResizeStateRef.current;
    if (!resizeState || resizeState.pointerId !== event.pointerId) return;
    event.preventDefault();
    event.stopPropagation();
    // bar 在堆砌区顶部：上拖（deltaY < 0）增高，下拖减高。
    const pointerY = getCompactHistoryResizePointerY(event);
    const deltaY = pointerY - resizeState.startPointerY;
    const rawHeight = resizeState.startHeight - deltaY;
    const maxHeight = getCompactHistoryDragMaxHeight();
    const nextHeight = Math.min(getClampedCompactHistorySlotHeight(rawHeight), maxHeight);
    const hitLimit = rawHeight < COMPACT_HISTORY_SLOT_MIN_HEIGHT || rawHeight > maxHeight;
    if (nextHeight === resizeState.lastHeight) {
      if (hitLimit) {
        resizeState.startPointerY = pointerY;
        resizeState.startHeight = nextHeight;
        resizeState.limitStalled = true;
      }
      return;
    }
    resizeState.heightChanged = true;
    resizeState.limitStalled = hitLimit;
    resizeState.lastHeight = nextHeight;
    setCompactHistoryResizeContentLocked(true);
    if (hitLimit) {
      resizeState.startPointerY = pointerY;
      resizeState.startHeight = nextHeight;
    }
    setCompactHistorySlotHeight(nextHeight);
    applyCompactHistorySlotHeightVar(nextHeight);
  }, [applyCompactHistorySlotHeightVar, getClampedCompactHistorySlotHeight, getCompactHistoryDragMaxHeight]);

  const handleCompactHistoryResizePointerUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    finishCompactHistoryResize(event);
  }, [finishCompactHistoryResize]);

  const handleCompactHistoryResizePointerCancel = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    finishCompactHistoryResize(event);
  }, [finishCompactHistoryResize]);

  useEffect(() => {
    if (isCompactSurface && compactExportHistoryMounted) return;
    cancelCompactHistoryResize();
  }, [cancelCompactHistoryResize, compactExportHistoryMounted, isCompactSurface]);

  useEffect(() => () => {
    cancelCompactHistoryResize();
  }, [cancelCompactHistoryResize]);

  // 把已存/恢复的高度写进 CSS 变量（覆盖默认公式）；slot 为 null 时清掉、回落默认。
  useEffect(() => {
    if (!isCompactSurface) return;
    applyCompactHistorySlotHeightVar(compactHistorySlotHeight);
  }, [applyCompactHistorySlotHeightVar, compactHistorySlotHeight, isCompactSurface]);

  // 视口 / 工作区 / compact surface 宽度变化后，按新约束重写 CSS 变量（用新 max clamp 显示高度）。
  // 刻意不改 state、不覆盖 storage：存量 raw 值保留，换屏 / 改宽再放大时能恢复；起拖死区另由
  // getCompactHistoryStartHeight 对基准 clamp 解决。
  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const reapplySlotHeight = () => applyCompactHistorySlotHeightVar(compactHistorySlotHeight);
    window.addEventListener('resize', reapplySlotHeight);
    window.addEventListener('neko:desktop-compact-layout-change', reapplySlotHeight);
    window.addEventListener('neko:compact-surface-resize-width-change', reapplySlotHeight);
    return () => {
      window.removeEventListener('resize', reapplySlotHeight);
      window.removeEventListener('neko:desktop-compact-layout-change', reapplySlotHeight);
      window.removeEventListener('neko:compact-surface-resize-width-change', reapplySlotHeight);
    };
  }, [applyCompactHistorySlotHeightVar, compactHistorySlotHeight, isCompactSurface]);

  return {
    historyResizeActive: compactHistoryResizeActive,
    historyResizeContentLocked: compactHistoryResizeContentLocked,
    onHistoryResizePointerDown: handleCompactHistoryResizePointerDown,
    onHistoryResizePointerMove: handleCompactHistoryResizePointerMove,
    onHistoryResizePointerUp: handleCompactHistoryResizePointerUp,
    onHistoryResizePointerCancel: handleCompactHistoryResizePointerCancel,
  };
}

export type CompactHistoryResize = ReturnType<typeof useCompactHistoryResize>;
