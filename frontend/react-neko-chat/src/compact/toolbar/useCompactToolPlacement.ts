import { useEffect, useLayoutEffect, useMemo } from 'react';
import {
  getCompactToolbarDepth,
  getCompactToolbarLayout,
  NO_TOOLBAR_INSETS,
} from './compactToolbarGeometry';
import { COMPACT_TOOLBAR_MAX_ITEMS } from './compactToolbarItems';
import { chooseCompactGrowDirection, type CompactGrowDirection, type CompactSurfaceGeometry } from '../layout/compactSurfaceLayout';
import type { CompactToolDrawerState } from './useCompactToolDrawer';

type CompactToolPlacementOptions = {
  drawer: CompactToolDrawerState;
  composerDisabled: boolean;
  compactToolbarFootprint: string;
  setCompactToolbarFootprint: (next: string) => void;
  compactGrowDirection: CompactGrowDirection;
  setCompactGrowDirection: (direction: CompactGrowDirection) => void;
  compactRoomBelow: number;
  setCompactRoomBelow: (room: number) => void;
  isCompactSurface: boolean;
  refreshCompactStackPlacement: () => void;
  compactGeometry: CompactSurfaceGeometry;
  compactTickerLift: number;
};

export function useCompactToolPlacement({
  drawer,
  composerDisabled,
  compactToolbarFootprint,
  setCompactToolbarFootprint,
  compactGrowDirection,
  setCompactGrowDirection,
  compactRoomBelow,
  setCompactRoomBelow,
  isCompactSurface,
  refreshCompactStackPlacement,
  compactGeometry,
  compactTickerLift,
}: CompactToolPlacementOptions) {
  const {
    compactToolDrawerOpen,
    compactToolPopoverId,
    setCompactToolPopoverId,
    compactPopoverReserve,
    compactSurfaceMeasuredWidth,
    compactToolbarInsets,
    compactToolbarTooNarrowForGuide,
    compactToolbarIds,
    compactToolbarGuideActive,
    measureCompactSpaceBelow,
    compactToolbarCountRef,
    compactDrawerShown,
    compactToolbarEditingShown,
  } = drawer;

  // ── 挂着的按钮摆在哪（compactToolbarGeometry.ts）：坐标以文字那一行的底边为零 ──
  const compactGlassTop = -(compactGeometry.sectionHeight
    + (compactGrowDirection === 'up' ? compactGeometry.attachmentHeight : 0));
  const compactToolbarGlassEdge = compactGrowDirection === 'up' ? compactGlassTop : compactGeometry.attachmentHeight;
  // 往上挂、上沿外面又有她那行小字：让到小字上面
  const compactToolbarExtraGap = compactGrowDirection === 'up' && compactTickerLift > 0
    ? Math.round(compactTickerLift) - 22
    : 0;
  // 引导临时补上以后可能超过 12 个：多出来的收着，不往外挂
  const compactToolbarHungCount = Math.min(compactToolbarIds.length, COMPACT_TOOLBAR_MAX_ITEMS);
  compactToolbarCountRef.current = compactToolbarHungCount;
  const compactToolbarLayoutInsets = compactToolbarGuideActive && compactToolbarTooNarrowForGuide ? NO_TOOLBAR_INSETS : compactToolbarInsets;
  const compactToolbarLayout = useMemo(() => getCompactToolbarLayout({
    width: compactSurfaceMeasuredWidth,
    count: compactToolbarHungCount,
    direction: compactGrowDirection,
    glassEdge: compactToolbarGlassEdge,
    extraGap: compactToolbarExtraGap,
    insets: compactToolbarLayoutInsets,
    roomBelow: compactRoomBelow,
  }), [
    compactGrowDirection,
    compactRoomBelow,
    compactSurfaceMeasuredWidth,
    compactToolbarExtraGap,
    compactToolbarGlassEdge,
    compactToolbarHungCount,
    compactToolbarLayoutInsets,
  ]);
  // 选项层已监听聊天条宽度。工具栏只需在方向或上下边界变化时触发重新定位。
  const compactToolbarNextFootprint = compactDrawerShown
    ? `${compactGrowDirection}:${compactToolbarLayout.box.top}:${compactToolbarLayout.box.height}`
    : '';
  if (compactToolbarNextFootprint !== compactToolbarFootprint) setCompactToolbarFootprint(compactToolbarNextFootprint);
  // 展开期间始终按往下挂的排布量空间。往上挂时会避开侧边按钮，排数可能不同。
  useLayoutEffect(() => {
    if (!compactToolDrawerOpen) return undefined;
    const downLayout = getCompactToolbarLayout({
      width: compactSurfaceMeasuredWidth,
      count: compactToolbarHungCount,
      direction: 'down',
      glassEdge: compactGeometry.attachmentHeight,
    });
    // 圆钮放不下就翻上去，连名字牌都放得下才翻回来，避免在边界反复换向。
    const needed = compactGrowDirection === 'up'
      ? downLayout.box.top + downLayout.box.height
      : getCompactToolbarDepth(downLayout);
    const recheck = () => {
      const room = Math.floor(measureCompactSpaceBelow());
      if (!Number.isFinite(room)) return;
      const direction = chooseCompactGrowDirection(room, needed);
      if (direction === 'down') setCompactRoomBelow(room);
      if (direction !== compactGrowDirection) setCompactGrowDirection(direction);
    };
    recheck();
    let frameId = 0;
    const scheduleRecheck = () => {
      if (frameId) return;
      frameId = window.requestAnimationFrame(() => {
        frameId = 0;
        recheck();
      });
    };
    const visualViewport = window.visualViewport;
    window.addEventListener('resize', scheduleRecheck);
    window.addEventListener('neko:compact-surface-layout-change', scheduleRecheck);
    window.addEventListener('neko:desktop-compact-layout-change', scheduleRecheck);
    visualViewport?.addEventListener('resize', scheduleRecheck);
    return () => {
      if (frameId) window.cancelAnimationFrame(frameId);
      window.removeEventListener('resize', scheduleRecheck);
      window.removeEventListener('neko:compact-surface-layout-change', scheduleRecheck);
      window.removeEventListener('neko:desktop-compact-layout-change', scheduleRecheck);
      visualViewport?.removeEventListener('resize', scheduleRecheck);
    };
  }, [
    compactGeometry.attachmentHeight,
    compactGrowDirection,
    compactSurfaceMeasuredWidth,
    compactToolDrawerOpen,
    compactToolbarHungCount,
    measureCompactSpaceBelow,
  ]);
  // 往上挂着或弹出向上浮层时，条上方的东西（历史、音乐条、串门条、推荐卡）整体顺滑上移避让
  const compactToolbarHangersReserve = compactDrawerShown && compactGrowDirection === 'up'
    ? Math.ceil(compactGlassTop - compactToolbarLayout.highest) + 12
    : 0;
  const compactToolbarReserve = compactDrawerShown
    ? Math.max(compactToolbarHangersReserve, compactPopoverReserve.above)
    : 0;
  // 往下挂着时它们吊在玻璃外面：条停得太靠上、那些东西到了条下方，要排在按钮下面
  const compactToolbarHangersBelowReserve = compactDrawerShown && compactGrowDirection === 'down'
    ? Math.ceil(compactToolbarLayout.box.height)
    : 0;
  const compactToolbarBelowReserve = compactDrawerShown
    ? Math.max(compactToolbarHangersBelowReserve, compactPopoverReserve.below)
    : 0;
  useEffect(() => {
    const root = document.documentElement;
    if (!isCompactSurface) {
      root.style.removeProperty('--compact-tool-hang-reserve');
      root.style.removeProperty('--compact-tool-hang-below-reserve');
      refreshCompactStackPlacement();
      return undefined;
    }
    root.style.setProperty('--compact-tool-hang-reserve', `${compactToolbarReserve}px`);
    root.style.setProperty('--compact-tool-hang-below-reserve', `${compactToolbarBelowReserve}px`);
    refreshCompactStackPlacement();
    return undefined;
  }, [compactToolbarBelowReserve, compactToolbarReserve, isCompactSurface, refreshCompactStackPlacement]);
  useEffect(() => () => {
    const root = document.documentElement;
    root.style.removeProperty('--compact-tool-hang-reserve');
    root.style.removeProperty('--compact-tool-hang-below-reserve');
  }, []);

  // 上方的东西（历史、音乐条、选项在上方时）要让开上沿的小字
  useEffect(() => {
    if (!isCompactSurface) return undefined;
    document.documentElement.style.setProperty('--compact-speech-ticker-lift', `${compactTickerLift.toFixed(1)}px`);
    refreshCompactStackPlacement();
    return () => {
      document.documentElement.style.removeProperty('--compact-speech-ticker-lift');
      refreshCompactStackPlacement();
    };
  }, [compactTickerLift, isCompactSurface, refreshCompactStackPlacement]);

  const compactToolPopoverVisible = compactToolPopoverId !== null
    && compactDrawerShown
    && !compactToolbarEditingShown
    && !compactToolbarGuideActive
    && !composerDisabled
    && compactToolbarIds.slice(0, compactToolbarLayout.count).includes(compactToolPopoverId);
  useEffect(() => {
    if (compactToolPopoverId !== null && !compactToolPopoverVisible) {
      setCompactToolPopoverId(null);
    }
  }, [compactToolPopoverId, compactToolPopoverVisible]);

  return {
    compactGlassTop,
    compactToolbarLayout,
    compactToolPopoverVisible,
  };
}

export type CompactToolPlacement = ReturnType<typeof useCompactToolPlacement>;
