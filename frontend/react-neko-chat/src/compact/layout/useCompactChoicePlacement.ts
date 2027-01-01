import { useState, useEffect, useLayoutEffect, useRef } from 'react';
import { chooseCompactChoicePlacement } from './compactSurfaceLayout';
import { useCompactStackPlacement } from './useCompactStackPlacement';
import type { ChatWindowSchemaProps, GalgameOption } from '../../message-schema';
import { isDesktopCompactSurfaceLayoutActive, type DesktopCompactChoicePlacementLayout } from './desktop-layout';

const COMPACT_CHOICE_PLACEMENT_HYSTERESIS = 24;
const DESKTOP_CHOICE_LAYOUT_FALLBACK_MS = 500;

function getDesktopCompactLayout(event?: Event) {
  const eventDetail = event instanceof CustomEvent ? event.detail : null;
  if (eventDetail && typeof eventDetail === 'object') {
    return eventDetail as DesktopCompactChoicePlacementLayout;
  }
  return (window as typeof window & {
    __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
  }).__nekoDesktopCompactLayout;
}

type CompactChoicePlacementOptions = {
  storyPlacementKey: string | null;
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
  storyPlacementKey,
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
  const [compactChoiceLayoutPending, setCompactChoiceLayoutPending] = useState(!isCompactSurface);
  // A new story panel starts in the measurable, inert state used by the
  // compact fold. Publish its first placement and visibility in one render.
  const [placedStory, setPlacedStory] = useState<string | null>(null);
  useLayoutEffect(() => {
    if (!storyPlacementKey) setPlacedStory(null);
  }, [storyPlacementKey]);
  const [layoutCheck, setLayoutCheck] = useState<{ height: number; reveal: () => void } | null>(null);
  const refreshCompactStackPlacement = useCompactStackPlacement({
    enabled: isCompactSurface,
    shellRef: compactInputShellRef,
    frameRef: compactFrameRef,
  });

  // 收放期间桌面窗口沿用收起前的大小。布局等待跟随聊天条，选项清空再到达也不打断或重启等待。
  useLayoutEffect(() => {
    if (!isCompactSurface) {
      // 减弱动态效果时，恢复的第一帧里放线就已结束。提前挂起，避免漏掉同步的 idle 事件。
      setCompactChoiceLayoutPending(true);
      return;
    }
    const shell = compactInputShellRef.current;
    if (!shell) return;

    let fallback: number | undefined;
    const cancelWait = () => {
      window.clearTimeout(fallback);
      window.removeEventListener('neko:desktop-compact-layout-change', onLayout);
      setLayoutCheck(null);
    };
    function reveal() {
      cancelWait();
      setCompactChoiceLayoutPending(false);
    }
    function onLayout(event: Event) {
      const height = Number(getDesktopCompactLayout(event)?.windowBounds?.height);
      setLayoutCheck({ height, reveal });
    }
    const syncFold = () => {
      cancelWait();
      if (shell.hasAttribute('data-compact-yarn-phase')) {
        setCompactChoiceLayoutPending(true);
      } else if (!shell.hasAttribute('data-compact-yarn-rolling') && isDesktopCompactSurfaceLayoutActive()) {
        window.addEventListener('neko:desktop-compact-layout-change', onLayout);
        // 宿主未回传布局时也不能让选项一直藏着。
        fallback = window.setTimeout(reveal, DESKTOP_CHOICE_LAYOUT_FALLBACK_MS);
      } else {
        // 宿主拒绝接手时，静止的小球仍有 rolling 样式。由 compactCollapsing 隐藏选项，复位时随内容一起恢复。
        setCompactChoiceLayoutPending(false);
      }
    };
    syncFold();
    window.addEventListener('neko:compact-yarn-fold-state', syncFold);
    return () => {
      cancelWait();
      window.removeEventListener('neko:compact-yarn-fold-state', syncFold);
    };
  }, [isCompactSurface, compactInputShellRef]);

  // 同一次通知也可能让选项换边。等 React 把新方位写进 DOM 后再量，越界时沿用原来的超时上限。
  useLayoutEffect(() => {
    if (!layoutCheck || !isCompactSurface) return;
    const { height, reveal } = layoutCheck;
    const rect = compactChoiceLayerRef.current?.getBoundingClientRect();
    if (rect && rect.height > 0 && Number.isFinite(height) && (rect.top < 0 || rect.bottom > height)) return;
    reveal();
  }, [layoutCheck, isCompactSurface]);

  useEffect(() => {
    if (!isCompactSurface) return;
    if (!compactChoiceLayerOpen) return;

    const shellNode = compactInputShellRef.current;
    const layerNode = compactChoiceLayerRef.current;
    if (!shellNode || !layerNode) return;

    const gap = 16;
    let frameId: number | null = null;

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
      return { left, top, width, height };
    };

    const getDesktopPlacementSpace = (
      surfaceRect: { top: number; height: number },
      layout?: DesktopCompactChoicePlacementLayout | null,
    ) => {
      const windowBounds = layout?.windowBounds ?? getDesktopCompactLayout()?.windowBounds;
      const workArea = layout?.workArea ?? getDesktopCompactLayout()?.workArea;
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

    // 拖动时立即跟随聊天条，下一帧再判断上下位置。两次都要让开附件、工具栏和上沿的小字。
    const syncChoiceLayerSurfaceVars = (layout?: DesktopCompactChoicePlacementLayout | null) => {
      const nextShellNode = compactInputShellRef.current;
      const layerNode = compactChoiceLayerRef.current;
      if (!nextShellNode || !layerNode) return null;

      const shellRect = nextShellNode.getBoundingClientRect();
      const desktopRect = getDesktopLayoutSurfaceRect(layout);
      const rect = desktopRect ?? shellRect;
      let top = rect.top;
      let bottom = rect.top + rect.height;
      // 桌面布局可能先于 DOM 更新。宿主按底边对齐，先把条内各部分的实测坐标移到同一底边。
      const offsetY = desktopRect && shellRect.height > 0 ? bottom - shellRect.bottom : 0;
      const frameRect = compactFrameRef.current?.getBoundingClientRect();
      if (frameRect && frameRect.height > 0) {
        top = Math.min(top, frameRect.top + offsetY);
        bottom = Math.max(bottom, frameRect.bottom + offsetY);
      }
      const hangers = nextShellNode.querySelector<HTMLElement>('.compact-input-tool-drawer[data-compact-input-tool-drawer-open="true"]');
      const hangersRect = hangers?.getBoundingClientRect();
      const hangDown = hangers?.getAttribute('data-compact-input-tool-drawer-direction') === 'down';
      if (hangersRect && hangersRect.height > 0) {
        if (hangDown) bottom = Math.max(bottom, hangersRect.bottom + offsetY);
        else top = Math.min(top, hangersRect.top + offsetY);
      }
      const speechNode = compactSpeechRef.current;
      if (speechNode?.getAttribute('data-speech-position') === 'ticker') {
        const labelRect = speechNode.querySelector('.compact-chat-speech-label')?.getBoundingClientRect();
        if (labelRect && labelRect.height > 0) top = Math.min(top, labelRect.top + offsetY);
      }
      layerNode.toggleAttribute('data-compact-choice-beside-buttons', hangDown);
      layerNode.style.setProperty('--compact-choice-surface-left', `${rect.left}px`);
      layerNode.style.setProperty('--compact-choice-surface-top', `${top}px`);
      layerNode.style.setProperty('--compact-choice-surface-width', `${Math.max(1, rect.width)}px`);
      layerNode.style.setProperty('--compact-choice-surface-height', `${Math.max(1, bottom - top)}px`);
      return { layerNode, surfaceRect: { top, bottom, height: bottom - top } };
    };

    const updatePlacement = (desktopLayoutOverride?: DesktopCompactChoicePlacementLayout | null) => {
      const desktopLayout = desktopLayoutOverride ?? getDesktopCompactLayout();
      const anchor = syncChoiceLayerSurfaceVars(desktopLayout);
      if (!anchor) return;
      const { layerNode: nextLayerNode, surfaceRect } = anchor;
      if (storyPlacementKey) setPlacedStory(storyPlacementKey);
      const desktopForcedPlacement = desktopLayout?.compactChoicePlacement;
      const layerRect = nextLayerNode.getBoundingClientRect();
      const layerHeight = Math.max(layerRect.height, nextLayerNode.scrollHeight);
      const viewportHeight = window.visualViewport?.height ?? window.innerHeight;
      const desktopSpace = getDesktopPlacementSpace(surfaceRect, desktopLayout);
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

    syncChoiceLayerSurfaceVars(getDesktopCompactLayout());
    schedulePlacementUpdate();

    const visualViewport = window.visualViewport;
    const handleCompactSurfaceLayoutChange = (event: Event) => {
      if (event instanceof CustomEvent && event.detail?.dragging && !getDesktopCompactLayout()) {
        syncChoiceLayerSurfaceVars();
      }
      schedulePlacementUpdate();
    };
    const handleDesktopCompactLayoutChange = (event: Event) => {
      const layout = getDesktopCompactLayout(event);
      if (layerNode.hasAttribute('inert')) {
        // 等待展开时，方位和窗口边界要在同一次渲染中生效。取消旧帧，防止它再写回上一次布局。
        if (frameId !== null) window.cancelAnimationFrame(frameId);
        frameId = null;
        scheduledDesktopLayoutOverride = undefined;
        updatePlacement(layout);
        return;
      }
      syncChoiceLayerSurfaceVars(layout);
      schedulePlacementUpdateWithDesktopLayout(layout);
    };
    window.addEventListener('resize', schedulePlacementUpdate);
    window.addEventListener('neko:compact-surface-layout-change', handleCompactSurfaceLayoutChange);
    // 选项可能在放线结束后才到。捕获阶段先更新定位变量，让 onLayout 总能按本次通知的坐标检查越界。
    window.addEventListener('neko:desktop-compact-layout-change', handleDesktopCompactLayoutChange, true);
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
      window.removeEventListener('neko:compact-surface-layout-change', handleCompactSurfaceLayoutChange);
      window.removeEventListener('neko:desktop-compact-layout-change', handleDesktopCompactLayoutChange, true);
      visualViewport?.removeEventListener('resize', schedulePlacementUpdate);
      visualViewport?.removeEventListener('scroll', schedulePlacementUpdate);
      observer?.disconnect();
    };
    // 挂着的按钮开合、多一排少一排、换了边：选项跟着让
  }, [compactChoiceLayerOpen, compactToolbarFootprint, galgameOptions.length, galgameOptionsLoading, isCompactSurface, choicePrompt, storyPlacementKey, refreshCompactStackPlacement, visitBarVisible]);

  // 工具栏换排等变化会重建上面的监听。新一帧量完前保留原来的间距，避免聊天记录跳到选项的位置。
  useEffect(() => {
    if (!compactChoiceLayerOpen) return;
    return () => {
      document.documentElement.style.removeProperty('--compact-choice-above-reserve');
      document.documentElement.style.removeProperty('--compact-choice-below-reserve');
      refreshCompactStackPlacement();
    };
  }, [compactChoiceLayerOpen, refreshCompactStackPlacement]);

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
    compactChoiceLayoutPending: compactChoiceLayoutPending ||
      (storyPlacementKey !== null && placedStory !== storyPlacementKey),
    refreshCompactStackPlacement,
  };
}
