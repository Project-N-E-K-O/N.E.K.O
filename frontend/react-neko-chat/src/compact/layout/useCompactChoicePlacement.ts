import { useState, useEffect, useRef } from 'react';
import { chooseCompactChoicePlacement } from './compactSurfaceLayout';
import { useCompactStackPlacement } from './useCompactStackPlacement';
import type { ChatWindowSchemaProps, GalgameOption } from '../../message-schema';
import type { DesktopCompactChoicePlacementLayout } from './desktop-layout';

const COMPACT_CHOICE_PLACEMENT_HYSTERESIS = 24;

type CompactChoicePlacementOptions = {
  galgameOptions: GalgameOption[];
  galgameOptionsLoading: boolean;
  choicePrompt: ChatWindowSchemaProps['choicePrompt'];
  compactInputShellRef: React.RefObject<HTMLDivElement>;
  compactToolbarFootprint: string;
  compactFrameRef: React.RefObject<HTMLDivElement>;
  isCompactSurface: boolean;
  visitBarVisible: boolean;
  compactChoiceLayerOpen: boolean;
  compactSpeechRef: React.RefObject<HTMLDivElement>;
};

export function useCompactChoicePlacement({
  galgameOptions,
  galgameOptionsLoading,
  choicePrompt,
  compactInputShellRef,
  compactToolbarFootprint,
  compactFrameRef,
  isCompactSurface,
  visitBarVisible,
  compactChoiceLayerOpen,
  compactSpeechRef,
}: CompactChoicePlacementOptions) {
  const compactChoiceLayerRef = useRef<HTMLDivElement | null>(null);
  const compactVisitLayerRef = useRef<HTMLDivElement | null>(null);
  const [compactChoiceLayerPlacement, setCompactChoiceLayerPlacement] = useState<'above' | 'below'>('above');
  const refreshCompactStackPlacement = useCompactStackPlacement({
    enabled: isCompactSurface,
    shellRef: compactInputShellRef,
    frameRef: compactFrameRef,
  });

  useEffect(() => {
    if (!isCompactSurface) return;
    if (!compactChoiceLayerOpen) return;

    const shellNode = compactInputShellRef.current;
    const layerNode = compactChoiceLayerRef.current;
    if (!shellNode || !layerNode) return;

    const gap = 16;
    let frameId: number | null = null;

    const syncChoiceLayerSurfaceVars = (
      surfaceRect: { left: number; top: number; width: number; height: number },
      layerNode: HTMLElement,
    ) => {
      layerNode.style.setProperty('--compact-choice-surface-left', `${surfaceRect.left}px`);
      layerNode.style.setProperty('--compact-choice-surface-top', `${surfaceRect.top}px`);
      layerNode.style.setProperty('--compact-choice-surface-width', `${Math.max(1, surfaceRect.width)}px`);
      layerNode.style.setProperty('--compact-choice-surface-height', `${Math.max(1, surfaceRect.height)}px`);
    };

    const getDesktopCompactLayout = (event?: Event) => {
      const eventDetail = event instanceof CustomEvent ? event.detail : null;
      if (eventDetail && typeof eventDetail === 'object') {
        return eventDetail as DesktopCompactChoicePlacementLayout;
      }
      return (window as typeof window & {
        __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
      }).__nekoDesktopCompactLayout;
    };

    const getDesktopLayoutSurfaceRect = (layout?: DesktopCompactChoicePlacementLayout | null) => {
      const surface = layout?.surface;
      const left = Number(surface?.left);
      const top = Number(surface?.top);
      const width = Number(surface?.width);
      const height = Number(surface?.height);
      if (
        !Number.isFinite(left)
        || !Number.isFinite(top)
        || !Number.isFinite(width)
        || !Number.isFinite(height)
        || width <= 0
        || height <= 0
      ) {
        return null;
      }
      return {
        left,
        top,
        right: left + width,
        bottom: top + height,
        width,
        height,
      };
    };

    const syncChoiceLayerSurfaceVarsFromDesktopLayout = (layout?: DesktopCompactChoicePlacementLayout | null) => {
      const nextLayerNode = compactChoiceLayerRef.current;
      if (!nextLayerNode) return false;
      const surfaceRect = getDesktopLayoutSurfaceRect(layout ?? getDesktopCompactLayout());
      if (!surfaceRect) return false;
      syncChoiceLayerSurfaceVars(surfaceRect, nextLayerNode);
      return true;
    };

    const getDesktopPlacementSpace = (surfaceRect: { top: number; height: number }) => {
      const layout = (window as typeof window & {
        __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
      }).__nekoDesktopCompactLayout;
      const windowBounds = layout?.windowBounds;
      const workArea = layout?.workArea;
      const windowY = Number(windowBounds?.y);
      const workAreaY = Number(workArea?.y);
      const workAreaHeight = Number(workArea?.height);
      if (
        !Number.isFinite(windowY)
        || !Number.isFinite(workAreaY)
        || !Number.isFinite(workAreaHeight)
        || workAreaHeight <= 0
      ) {
        return null;
      }

      const layoutSurfaceTop = Number(layout?.surface?.top);
      const layoutSurfaceHeight = Number(layout?.surface?.height);
      const measuredTop = Number.isFinite(surfaceRect.top) ? surfaceRect.top : layoutSurfaceTop;
      const measuredHeight = Number.isFinite(surfaceRect.height) && surfaceRect.height > 0
        ? surfaceRect.height
        : layoutSurfaceHeight;
      const surfaceScreenTop = windowY + (Number.isFinite(measuredTop) ? measuredTop : 0);
      const surfaceScreenBottom = surfaceScreenTop
        + (Number.isFinite(measuredHeight) && measuredHeight > 0 ? measuredHeight : Math.max(1, surfaceRect.height));
      const workAreaBottom = workAreaY + workAreaHeight;
      return {
        availableAbove: Math.max(0, surfaceScreenTop - workAreaY),
        availableBelow: Math.max(0, workAreaBottom - surfaceScreenBottom),
      };
    };

    // 选项贴着玻璃：玻璃往下长了（附件）就贴着玻璃的底边；在上方时要让开上沿那行小字。
    // 挂着的按钮和选项抢同一侧时，按钮贴着条（它们连在毛线球上），选项排在按钮外面
    const unionWithGlass = (rect: { left: number; top: number; width: number; height: number }) => {
      let top = rect.top;
      let bottom = rect.top + rect.height;
      const frameRect = compactFrameRef.current?.getBoundingClientRect();
      if (frameRect && frameRect.height > 0) {
        top = Math.min(top, frameRect.top);
        bottom = Math.max(bottom, frameRect.bottom);
      }
      const hangers = compactInputShellRef.current
        ?.querySelector<HTMLElement>('.compact-input-tool-drawer[data-compact-input-tool-drawer-open="true"]');
      const hangersRect = hangers?.getBoundingClientRect();
      const hangDown = hangers?.getAttribute('data-compact-input-tool-drawer-direction') === 'down';
      if (hangersRect && hangersRect.height > 0) {
        if (hangDown) bottom = Math.max(bottom, hangersRect.bottom);
        else top = Math.min(top, hangersRect.top);
      }
      compactChoiceLayerRef.current?.toggleAttribute('data-compact-choice-beside-buttons', hangDown);
      const speechNode = compactSpeechRef.current;
      if (speechNode?.getAttribute('data-speech-position') === 'ticker') {
        const labelRect = speechNode.querySelector('.compact-chat-speech-label')?.getBoundingClientRect();
        if (labelRect && labelRect.height > 0) top = Math.min(top, labelRect.top);
      }
      return { left: rect.left, top, width: rect.width, height: bottom - top, right: rect.left + rect.width, bottom };
    };

    const updatePlacement = (desktopLayoutOverride?: DesktopCompactChoicePlacementLayout | null) => {
      const nextShellNode = compactInputShellRef.current;
      const nextLayerNode = compactChoiceLayerRef.current;
      if (!nextShellNode || !nextLayerNode) return;

      const desktopLayout = desktopLayoutOverride ?? getDesktopCompactLayout();
      const desktopForcedPlacement = desktopLayout?.compactChoicePlacement;
      const shellRect = nextShellNode.getBoundingClientRect();
      const desktopLayoutSurfaceRect = getDesktopLayoutSurfaceRect(desktopLayout);
      const surfaceRect = unionWithGlass(desktopLayoutSurfaceRect ?? shellRect);
      syncChoiceLayerSurfaceVars(surfaceRect, nextLayerNode);
      const layerRect = nextLayerNode.getBoundingClientRect();
      const layerHeight = Math.max(layerRect.height, nextLayerNode.scrollHeight);
      const viewportHeight = window.visualViewport?.height ?? window.innerHeight;
      const desktopSpace = getDesktopPlacementSpace(surfaceRect);
      const availableBelow = desktopSpace?.availableBelow ?? Math.max(0, viewportHeight - surfaceRect.bottom);
      const availableAbove = desktopSpace?.availableAbove ?? Math.max(0, surfaceRect.top);
      const visitLayerNode = compactVisitLayerRef.current;
      const measuredVisitReserve = visitBarVisible && visitLayerNode
        ? Math.ceil(Math.max(visitLayerNode.getBoundingClientRect().height, visitLayerNode.scrollHeight)) + 22
        : 0;
      const cssVisitReserve = Number.parseFloat(window.getComputedStyle(document.documentElement)
        .getPropertyValue('--compact-visit-layer-reserved-block-size')) || 0;
      const visitReserve = visitBarVisible ? Math.max(measuredVisitReserve, cssVisitReserve) : 0;
      const requiredBelow = layerHeight + gap;
      const requiredAbove = layerHeight + gap + visitReserve;
      const setAvailableBlockSize = (placement: 'above' | 'below') => {
        const available = placement === 'above'
          ? availableAbove - gap - visitReserve
          : availableBelow - gap;
        nextLayerNode.style.setProperty('--compact-choice-available-block-size', `${Math.max(0, Math.floor(available))}px`);
      };
      // 选项在上方时，历史整体让到选项上面；历史到了条下方、选项也在下方时，让到选项下面。
      // 桌面壳指定位置和自己判断的两条路都要写
      const setStackReserve = (placement: 'above' | 'below') => {
        const reserve = `${Math.ceil(layerHeight) + 12}px`;
        document.documentElement.style.setProperty('--compact-choice-above-reserve', placement === 'above' ? reserve : '0px');
        document.documentElement.style.setProperty('--compact-choice-below-reserve', placement === 'below' ? reserve : '0px');
        refreshCompactStackPlacement();
      };
      if (desktopForcedPlacement === 'above' || desktopForcedPlacement === 'below') {
        setAvailableBlockSize(desktopForcedPlacement);
        setStackReserve(desktopForcedPlacement);
        setCompactChoiceLayerPlacement(current => (current === desktopForcedPlacement ? current : desktopForcedPlacement));
        return;
      }
      // 优先在条的下方；下方放不下才到上方（夹在条和历史之间）。带迟滞，在边界上不来回翻
      setCompactChoiceLayerPlacement((current) => {
        const placement = chooseCompactChoicePlacement({
          current,
          availableBelow,
          availableAbove,
          requiredBelow,
          requiredAbove,
          hysteresis: COMPACT_CHOICE_PLACEMENT_HYSTERESIS,
        });
        setAvailableBlockSize(placement);
        setStackReserve(placement);
        return placement;
      });
    };

    let scheduledDesktopLayoutOverride: DesktopCompactChoicePlacementLayout | null | undefined;
    const schedulePlacementUpdate = () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      frameId = window.requestAnimationFrame(() => {
        frameId = null;
        const desktopLayoutOverride = scheduledDesktopLayoutOverride;
        scheduledDesktopLayoutOverride = undefined;
        updatePlacement(desktopLayoutOverride);
      });
    };
    const schedulePlacementUpdateWithDesktopLayout = (layout?: DesktopCompactChoicePlacementLayout | null) => {
      scheduledDesktopLayoutOverride = layout;
      schedulePlacementUpdate();
    };

    syncChoiceLayerSurfaceVarsFromDesktopLayout();
    schedulePlacementUpdate();

    const visualViewport = window.visualViewport;
    const handleDesktopCompactLayoutChange = (event: Event) => {
      const layout = getDesktopCompactLayout(event);
      syncChoiceLayerSurfaceVarsFromDesktopLayout(layout);
      schedulePlacementUpdateWithDesktopLayout(layout);
    };
    window.addEventListener('resize', schedulePlacementUpdate);
    window.addEventListener('neko:compact-surface-layout-change', schedulePlacementUpdate);
    window.addEventListener('neko:desktop-compact-layout-change', handleDesktopCompactLayoutChange);
    visualViewport?.addEventListener('resize', schedulePlacementUpdate);
    visualViewport?.addEventListener('scroll', schedulePlacementUpdate);

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => {
        schedulePlacementUpdate();
      });
      observer.observe(shellNode);
      observer.observe(layerNode);
      // 玻璃往下长（附件）时外框不变高，要看玻璃本身
      if (compactFrameRef.current) observer.observe(compactFrameRef.current);
      // 她那一行在条外面（上沿小字）展开、收起时，外框和玻璃都不变：要看那一行自己，选项在上方时跟着让开
      const speechNode = compactSpeechRef.current;
      if (speechNode) {
        observer.observe(speechNode);
        const speechLabel = speechNode.querySelector('.compact-chat-speech-label');
        if (speechLabel) observer.observe(speechLabel);
      }
      const visitLayerNode = compactVisitLayerRef.current;
      if (visitBarVisible && visitLayerNode) observer.observe(visitLayerNode);
    }

    return () => {
      if (frameId !== null) {
        window.cancelAnimationFrame(frameId);
      }
      window.removeEventListener('resize', schedulePlacementUpdate);
      window.removeEventListener('neko:compact-surface-layout-change', schedulePlacementUpdate);
      window.removeEventListener('neko:desktop-compact-layout-change', handleDesktopCompactLayoutChange);
      visualViewport?.removeEventListener('resize', schedulePlacementUpdate);
      visualViewport?.removeEventListener('scroll', schedulePlacementUpdate);
      observer?.disconnect();
      document.documentElement.style.removeProperty('--compact-choice-above-reserve');
      document.documentElement.style.removeProperty('--compact-choice-below-reserve');
      refreshCompactStackPlacement();
    };
    // 挂着的按钮开合、多一排少一排、换了边：选项跟着让
  }, [compactChoiceLayerOpen, compactToolbarFootprint, galgameOptions.length, galgameOptionsLoading, isCompactSurface, choicePrompt, refreshCompactStackPlacement, visitBarVisible]);

  useEffect(() => {
    if (!isCompactSurface || !visitBarVisible) return;

    const layerNode = compactVisitLayerRef.current;
    if (!layerNode) return;

    // 坐标直接继承 documentElement 上与聊天框相同的实时 CSS 变量。
    // 不再把位置复制到 Portal 的内联变量并延迟到下一帧，否则连续拖拽时会明显落后。
    const syncVisitLayerReservedBlockSize = () => {
      const nextLayerNode = compactVisitLayerRef.current;
      if (!nextLayerNode) return;
      const visitLayerHeight = Math.max(nextLayerNode.getBoundingClientRect().height, nextLayerNode.scrollHeight);
      document.documentElement.style.setProperty(
        '--compact-visit-layer-reserved-block-size',
        `${Math.ceil(visitLayerHeight) + 22}px`,
      );
      refreshCompactStackPlacement();
    };

    syncVisitLayerReservedBlockSize();

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(syncVisitLayerReservedBlockSize);
      observer.observe(layerNode);
    }

    return () => {
      observer?.disconnect();
      document.documentElement.style.removeProperty('--compact-visit-layer-reserved-block-size');
      refreshCompactStackPlacement();
    };
  }, [isCompactSurface, refreshCompactStackPlacement, visitBarVisible]);

  return {
    compactChoiceLayerRef,
    compactVisitLayerRef,
    compactChoiceLayerPlacement,
    refreshCompactStackPlacement,
  };
}
