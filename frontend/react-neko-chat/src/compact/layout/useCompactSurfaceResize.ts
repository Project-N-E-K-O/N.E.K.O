import {
  useState,
  useEffect,
  useRef,
  useCallback,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import type { ChatSurfaceGeometry } from '../../../../shared-contracts/chat-surface-protocol';
import {
  COMPACT_SURFACE_RESIZE_MIN_WIDTH,
  COMPACT_SURFACE_DEFAULT_WIDTH,
  COMPACT_SURFACE_RESIZE_MOBILE_MIN_WIDTH,
  COMPACT_SURFACE_RESIZE_MAX_WIDTH,
  COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER,
  COMPACT_SURFACE_RESIZE_MOBILE_VIEWPORT_GUTTER,
} from '../constants';
import {
  type DesktopCompactChoicePlacementLayout,
  isDesktopCompactSurfaceLayoutActive,
} from './desktop-layout';

type CompactSurfaceResizeSide = 'left' | 'right';

type CompactSurfaceResizeState = {
  pointerId: number;
  side: CompactSurfaceResizeSide;
  startPointerX: number;
  startWidth: number;
  lastWidth: number;
  limitStalled: boolean;
  anchorLeftScreen: number;
  anchorRightScreen: number;
  anchorTopScreen: number;
  surfaceHeight: number;
  captureTarget: Element | null;
};

function clampCompactSurfaceResizeWidth(
  width: number,
  maxAvailableWidth: number,
  minAvailableWidth = COMPACT_SURFACE_RESIZE_MIN_WIDTH,
  viewportGutter = COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER,
): number {
  const maxWidth = Math.max(
    0,
    Math.min(COMPACT_SURFACE_RESIZE_MAX_WIDTH, maxAvailableWidth - viewportGutter),
  );
  const minWidth = Math.min(minAvailableWidth, maxWidth || minAvailableWidth);
  return Math.round(Math.max(minWidth, Math.min(width, Math.max(minWidth, maxWidth))));
}

// A hosted WebContentsView can move independently of its native window.
// Read the view origin once at pointer-down, in the same units as the
// preload's surfaceScreenRect. Standalone windows use their live position.
function getResizeOrigin() {
  const desktop = window as typeof window & {
    nekoDesktopHost?: { chatSurface?: { getGeometry?: () => ChatSurfaceGeometry | null } };
  };
  try {
    const geometry = desktop.nekoDesktopHost?.chatSurface?.getGeometry?.();
    const bounds = geometry?.bounds;
    if (geometry?.hostKind !== 'standalone' && bounds && Number.isFinite(bounds.x) && Number.isFinite(bounds.y)) {
      return bounds;
    }
  } catch {
    // Older desktop builds can lose the bridge while the window is moving.
  }
  return { x: window.screenX, y: window.screenY };
}

function getCompactSurfaceResizePointerX(event: ReactPointerEvent<HTMLDivElement>): number {
  const screenX = Number(event.screenX);
  if (Number.isFinite(screenX)) {
    return screenX;
  }
  return event.clientX;
}

type CompactSurfaceResizeOptions = {
  compactInputShellRef: React.RefObject<HTMLDivElement>;
  isCompactSurface: boolean;
};

export function useCompactSurfaceResize({ compactInputShellRef, isCompactSurface }: CompactSurfaceResizeOptions) {
  const [compactSurfaceResizeWidth, setCompactSurfaceResizeWidth] = useState<number | null>(null);
  const compactSurfaceResizeStateRef = useRef<CompactSurfaceResizeState | null>(null);

  const getCompactSurfaceResizeMaxAvailableWidth = useCallback(() => {
    const desktopWindow = window as typeof window & {
      __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
    };
    const workAreaWidth = Number(desktopWindow.__nekoDesktopCompactLayout?.workArea?.width);
    if (Number.isFinite(workAreaWidth) && workAreaWidth > 0) {
      return workAreaWidth;
    }
    return window.innerWidth || COMPACT_SURFACE_RESIZE_MIN_WIDTH + COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER;
  }, []);
  const getCompactSurfaceResizeMinAvailableWidth = useCallback(() => (
    !document.body?.classList.contains('electron-chat-window')
      && !document.body?.classList.contains('lanlan-pet-mode')
      && !(window as typeof window & { __LANLAN_IS_ELECTRON_PET__?: boolean }).__LANLAN_IS_ELECTRON_PET__
      && window.innerWidth <= 768
      ? COMPACT_SURFACE_RESIZE_MOBILE_MIN_WIDTH
      : COMPACT_SURFACE_RESIZE_MIN_WIDTH
  ), []);
  const getCompactSurfaceResizeViewportGutter = useCallback(() => (
    !document.body?.classList.contains('electron-chat-window')
      && !document.body?.classList.contains('lanlan-pet-mode')
      && !(window as typeof window & { __LANLAN_IS_ELECTRON_PET__?: boolean }).__LANLAN_IS_ELECTRON_PET__
      && window.innerWidth <= 768
      ? COMPACT_SURFACE_RESIZE_MOBILE_VIEWPORT_GUTTER
      : COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER
  ), []);
  const getClampedCompactSurfaceResizeWidth = useCallback((width: number) => (
    clampCompactSurfaceResizeWidth(
      width,
      getCompactSurfaceResizeMaxAvailableWidth(),
      getCompactSurfaceResizeMinAvailableWidth(),
      getCompactSurfaceResizeViewportGutter(),
    )
  ), [
    getCompactSurfaceResizeMaxAvailableWidth,
    getCompactSurfaceResizeMinAvailableWidth,
    getCompactSurfaceResizeViewportGutter,
  ]);
  const getClampedCompactSurfaceResizeWidthForSide = useCallback((
    side: CompactSurfaceResizeSide,
    width: number,
    resizeState?: CompactSurfaceResizeState | null,
  ) => {
    const desktopWindow = window as typeof window & {
      __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
    };
    const workArea = desktopWindow.__nekoDesktopCompactLayout?.workArea;
    const areaX = Number(workArea?.x);
    const areaWidth = Number(workArea?.width);
    if (
      resizeState
      && isDesktopCompactSurfaceLayoutActive()
      && Number.isFinite(areaX)
      && Number.isFinite(areaWidth)
      && areaWidth > 0
    ) {
      const edgePad = COMPACT_SURFACE_RESIZE_VIEWPORT_GUTTER / 2;
      const areaLeft = areaX + edgePad;
      const areaRight = areaX + areaWidth - edgePad;
      const maxWidth = side === 'left'
        ? resizeState.anchorRightScreen - areaLeft
        : areaRight - resizeState.anchorLeftScreen;
      if (Number.isFinite(maxWidth) && maxWidth > 0) {
        const viewportGutter = getCompactSurfaceResizeViewportGutter();
        return clampCompactSurfaceResizeWidth(
          width,
          maxWidth + viewportGutter,
          getCompactSurfaceResizeMinAvailableWidth(),
          viewportGutter,
        );
      }
    }
    return getClampedCompactSurfaceResizeWidth(width);
  }, [
    getCompactSurfaceResizeMinAvailableWidth,
    getCompactSurfaceResizeViewportGutter,
    getClampedCompactSurfaceResizeWidth,
  ]);
  const getCurrentCompactSurfaceWidth = useCallback(() => {
    const frameWidth = compactInputShellRef.current
      ?.querySelector<HTMLElement>('.compact-chat-surface-frame, [data-compact-geometry-part="inputBody"], [data-compact-geometry-part="capsuleBody"]')
      ?.getBoundingClientRect().width;
    if (Number.isFinite(frameWidth) && frameWidth && frameWidth > 0) {
      return getClampedCompactSurfaceResizeWidth(frameWidth);
    }
    const desktopLayout = (window as typeof window & {
      __nekoDesktopCompactLayout?: {
        surfaceScreenRect?: {
          width?: number;
        } | null;
      } | null;
    }).__nekoDesktopCompactLayout;
    const desktopSurfaceWidth = Number(desktopLayout?.surfaceScreenRect?.width);
    if (isDesktopCompactSurfaceLayoutActive() && Number.isFinite(desktopSurfaceWidth) && desktopSurfaceWidth > 0) {
      return getClampedCompactSurfaceResizeWidth(desktopSurfaceWidth);
    }
    const rectWidth = compactInputShellRef.current?.getBoundingClientRect().width;
    if (Number.isFinite(rectWidth) && rectWidth && rectWidth > 0) {
      return getClampedCompactSurfaceResizeWidth(rectWidth);
    }
    const cssWidth = Number.parseFloat(
      window.getComputedStyle(document.documentElement).getPropertyValue('--compact-surface-width'),
    );
    if (Number.isFinite(cssWidth) && cssWidth > 0) {
      return getClampedCompactSurfaceResizeWidth(cssWidth);
    }
    return getClampedCompactSurfaceResizeWidth(COMPACT_SURFACE_DEFAULT_WIDTH);
  }, [getClampedCompactSurfaceResizeWidth]);
  const getCurrentCompactSurfaceFrameRect = useCallback(() => {
    const shell = compactInputShellRef.current;
    const rect = shell
      ?.querySelector<HTMLElement>('.compact-chat-surface-frame, [data-compact-geometry-part="inputBody"], [data-compact-geometry-part="capsuleBody"]')
      ?.getBoundingClientRect();
    if (
      rect
      && Number.isFinite(rect.left)
      && Number.isFinite(rect.top)
      && Number.isFinite(rect.width)
      && Number.isFinite(rect.height)
      && rect.width > 0
      && rect.height > 0
    ) {
      return rect;
    }
    const shellRect = shell?.getBoundingClientRect();
    if (
      shellRect
      && Number.isFinite(shellRect.left)
      && Number.isFinite(shellRect.top)
      && Number.isFinite(shellRect.width)
      && Number.isFinite(shellRect.height)
      && shellRect.width > 0
      && shellRect.height > 0
    ) {
      return shellRect;
    }
    return null;
  }, []);
  const compactSurfaceEffectiveWidth = isCompactSurface
    && compactSurfaceResizeWidth !== null
    ? getClampedCompactSurfaceResizeWidth(compactSurfaceResizeWidth)
    : null;

  const applyCompactSurfaceResizeWidthVar = useCallback((width: number | null) => {
    const shell = compactInputShellRef.current;
    if (isDesktopCompactSurfaceLayoutActive()) {
      document.documentElement.style.removeProperty('--compact-surface-resize-width');
      shell?.style.removeProperty('--compact-surface-resize-width');
      return;
    }
    if (width === null) {
      document.documentElement.style.removeProperty('--compact-surface-resize-width');
      shell?.style.removeProperty('--compact-surface-resize-width');
      return;
    }
    const value = `${getClampedCompactSurfaceResizeWidth(width)}px`;
    document.documentElement.style.setProperty('--compact-surface-resize-width', value);
    shell?.style.setProperty('--compact-surface-resize-width', value);
  }, [getClampedCompactSurfaceResizeWidth]);

  const dispatchCompactSurfaceResizeRequest = useCallback((
    side: CompactSurfaceResizeSide,
    width: number,
    phase: 'start' | 'move' | 'end',
    options?: { keepCarrier?: boolean },
  ) => {
    const resizeState = compactSurfaceResizeStateRef.current;
    const screenRect = resizeState ? {
      left: side === 'left' ? resizeState.anchorRightScreen - width : resizeState.anchorLeftScreen,
      top: resizeState.anchorTopScreen,
      width,
      height: resizeState.surfaceHeight,
      right: side === 'left' ? resizeState.anchorRightScreen : resizeState.anchorLeftScreen + width,
      bottom: resizeState.anchorTopScreen + resizeState.surfaceHeight,
    } : undefined;
    window.dispatchEvent(new CustomEvent('neko:compact-surface-resize-request', {
      detail: { side, width, phase, screenRect, keepCarrier: options?.keepCarrier === true },
    }));
  }, []);

  const finishCompactSurfaceResize = useCallback((event?: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = compactSurfaceResizeStateRef.current;
    if (!resizeState) return;
    if (event && resizeState.pointerId !== event.pointerId) return;
    dispatchCompactSurfaceResizeRequest(resizeState.side, resizeState.lastWidth, 'end', {
      keepCarrier: resizeState.limitStalled,
    });
    applyCompactSurfaceResizeWidthVar(null);
    setCompactSurfaceResizeWidth(null);
    const captureTarget = resizeState.captureTarget;
    if (captureTarget && typeof captureTarget.releasePointerCapture === 'function') {
      try {
        if (captureTarget.hasPointerCapture?.(resizeState.pointerId)) {
          captureTarget.releasePointerCapture(resizeState.pointerId);
        }
      } catch (_) {}
    }
    compactSurfaceResizeStateRef.current = null;
  }, [applyCompactSurfaceResizeWidthVar, dispatchCompactSurfaceResizeRequest]);

  const handleCompactSurfaceResizePointerDown = useCallback((
    side: CompactSurfaceResizeSide,
    event: ReactPointerEvent<HTMLDivElement>,
  ) => {
    if (!isCompactSurface) return;
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const startWidth = getCurrentCompactSurfaceWidth();
    const frameRect = getCurrentCompactSurfaceFrameRect();
    const shellRect = compactInputShellRef.current?.getBoundingClientRect();
    const desktopLayout = (window as typeof window & {
      __nekoDesktopCompactLayout?: {
        surfaceScreenRect?: {
          left?: number;
          top?: number;
          width?: number;
          height?: number;
          right?: number;
        };
      };
    }).__nekoDesktopCompactLayout;
    const desktopSurface = desktopLayout?.surfaceScreenRect;
    const origin = getResizeOrigin();
    const anchorLeftScreen = frameRect
      ? origin.x + frameRect.left
      : (
        Number.isFinite(desktopSurface?.left)
          ? Number(desktopSurface?.left)
          : (shellRect ? origin.x + shellRect.left : 0)
      );
    const anchorRightScreen = frameRect
      ? anchorLeftScreen + startWidth
      : (
        Number.isFinite(desktopSurface?.right)
          ? Number(desktopSurface?.right)
          : anchorLeftScreen + startWidth
      );
    const anchorTopScreen = frameRect
      ? origin.y + frameRect.top
      : (
        Number.isFinite(desktopSurface?.top)
          ? Number(desktopSurface?.top)
          : (shellRect ? origin.y + shellRect.top : 0)
      );
    const surfaceHeight = frameRect
      ? Math.max(1, frameRect.height)
      : (
        Number.isFinite(desktopSurface?.height) && Number(desktopSurface?.height) > 0
          ? Number(desktopSurface?.height)
          : Math.max(1, shellRect?.height ?? 58)
      );
    compactSurfaceResizeStateRef.current = {
      pointerId: event.pointerId,
      side,
      startPointerX: getCompactSurfaceResizePointerX(event),
      startWidth,
      lastWidth: startWidth,
      limitStalled: false,
      anchorLeftScreen,
      anchorRightScreen,
      anchorTopScreen,
      surfaceHeight,
      captureTarget: event.currentTarget,
    };
    applyCompactSurfaceResizeWidthVar(startWidth);
    if (!isDesktopCompactSurfaceLayoutActive()) {
      setCompactSurfaceResizeWidth(startWidth);
    }
    dispatchCompactSurfaceResizeRequest(side, startWidth, 'start');
    try {
      event.currentTarget.setPointerCapture?.(event.pointerId);
    } catch (_) {}
  }, [
    applyCompactSurfaceResizeWidthVar,
    dispatchCompactSurfaceResizeRequest,
    getCurrentCompactSurfaceFrameRect,
    getCurrentCompactSurfaceWidth,
    isCompactSurface,
  ]);

  const handleCompactSurfaceResizePointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = compactSurfaceResizeStateRef.current;
    if (!resizeState || resizeState.pointerId !== event.pointerId) return;
    event.preventDefault();
    event.stopPropagation();
    const pointerX = getCompactSurfaceResizePointerX(event);
    const deltaX = pointerX - resizeState.startPointerX;
    const signedDelta = resizeState.side === 'right' ? deltaX : -deltaX;
    const rawWidth = resizeState.startWidth + signedDelta;
    const nextWidth = getClampedCompactSurfaceResizeWidthForSide(
      resizeState.side,
      rawWidth,
      resizeState,
    );
    const hitLimit = nextWidth !== Math.round(rawWidth);
    if (nextWidth === resizeState.lastWidth) {
      if (hitLimit) {
        resizeState.startPointerX = pointerX;
        resizeState.startWidth = nextWidth;
        resizeState.limitStalled = true;
      }
      return;
    }
    resizeState.limitStalled = hitLimit;
    resizeState.lastWidth = nextWidth;
    if (hitLimit) {
      resizeState.startPointerX = pointerX;
      resizeState.startWidth = nextWidth;
    }
    applyCompactSurfaceResizeWidthVar(nextWidth);
    if (!isDesktopCompactSurfaceLayoutActive()) {
      setCompactSurfaceResizeWidth(nextWidth);
    }
    dispatchCompactSurfaceResizeRequest(resizeState.side, nextWidth, 'move');
  }, [applyCompactSurfaceResizeWidthVar, dispatchCompactSurfaceResizeRequest, getClampedCompactSurfaceResizeWidthForSide]);

  const handleCompactSurfaceResizePointerUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    finishCompactSurfaceResize(event);
  }, [finishCompactSurfaceResize]);

  const handleCompactSurfaceResizePointerCancel = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    finishCompactSurfaceResize(event);
  }, [finishCompactSurfaceResize]);

  useEffect(() => {
    if (!isCompactSurface || compactSurfaceEffectiveWidth === null) {
      applyCompactSurfaceResizeWidthVar(null);
      return;
    }
    applyCompactSurfaceResizeWidthVar(compactSurfaceEffectiveWidth);
    window.dispatchEvent(new CustomEvent('neko:compact-surface-resize-width-change', {
      detail: { width: compactSurfaceEffectiveWidth },
    }));
  }, [applyCompactSurfaceResizeWidthVar, compactSurfaceEffectiveWidth, isCompactSurface]);

  useEffect(() => () => {
    applyCompactSurfaceResizeWidthVar(null);
  }, [applyCompactSurfaceResizeWidthVar]);

  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const clampExistingWidth = () => {
      if (isDesktopCompactSurfaceLayoutActive()) {
        setCompactSurfaceResizeWidth(null);
        applyCompactSurfaceResizeWidthVar(null);
        return;
      }
      setCompactSurfaceResizeWidth(current => (
        current === null ? current : getClampedCompactSurfaceResizeWidth(current)
      ));
    };
    window.addEventListener('resize', clampExistingWidth);
    window.addEventListener('neko:desktop-compact-layout-change', clampExistingWidth);
    return () => {
      window.removeEventListener('resize', clampExistingWidth);
      window.removeEventListener('neko:desktop-compact-layout-change', clampExistingWidth);
    };
  }, [getClampedCompactSurfaceResizeWidth, isCompactSurface]);

  useEffect(() => {
    if (!isCompactSurface) return undefined;
    const syncAppliedResizeWidth = (event: Event) => {
      if (isDesktopCompactSurfaceLayoutActive()) {
        setCompactSurfaceResizeWidth(null);
        applyCompactSurfaceResizeWidthVar(null);
        return;
      }
      const resizeState = compactSurfaceResizeStateRef.current;
      if (!resizeState) return;
      const width = Number((event as CustomEvent).detail?.width);
      if (!Number.isFinite(width) || width <= 0) return;
      const appliedWidth = getClampedCompactSurfaceResizeWidth(width);
      resizeState.lastWidth = appliedWidth;
      applyCompactSurfaceResizeWidthVar(appliedWidth);
      setCompactSurfaceResizeWidth(appliedWidth);
    };
    window.addEventListener('neko:compact-surface-layout-change', syncAppliedResizeWidth);
    return () => {
      window.removeEventListener('neko:compact-surface-layout-change', syncAppliedResizeWidth);
    };
  }, [applyCompactSurfaceResizeWidthVar, getClampedCompactSurfaceResizeWidth, isCompactSurface]);

  return {
    compactSurfaceResizeStateRef,
    getCurrentCompactSurfaceWidth,
    compactSurfaceEffectiveWidth,
    handleCompactSurfaceResizePointerDown,
    handleCompactSurfaceResizePointerMove,
    handleCompactSurfaceResizePointerUp,
    handleCompactSurfaceResizePointerCancel,
  };
}
