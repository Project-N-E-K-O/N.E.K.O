import { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import {
  COMPACT_ATTACHMENT_ROW_HEIGHT,
  chooseCompactGrowDirection,
  type CompactGrowDirection,
} from '../compactSurfaceLayout';
import type { ComposerAttachment, CompactChatState } from '../message-schema';
import type { AvatarToolId } from '../avatarTools';
import { pinCompactInputToEnd } from './state-helpers';
import { COMPACT_GROW_EDGE_GAP, COMPACT_GEOMETRY_REFRESH_THROTTLE_MS } from './constants';
import type { DesktopCompactChoicePlacementLayout } from './desktop-layout';

type CompactGeometryAndGrowthOptions = {
  composerAttachments: ComposerAttachment[];
  visibleDraft: string;
  compactInputShellRef: React.RefObject<HTMLDivElement>;
  compactInputRef: React.RefObject<HTMLTextAreaElement>;
  compactToolDrawerOpen: boolean;
  compactToolDrawerOpenRef: React.RefObject<boolean>;
  compactGrowDirection: CompactGrowDirection;
  setCompactGrowDirection: (direction: CompactGrowDirection) => void;
  compactFrameRef: React.RefObject<HTMLDivElement>;
  activeAvatarToolId: AvatarToolId | null;
  isCompactSurface: boolean;
  effectiveCompactChatState: CompactChatState;
  compactTextInputVisible: boolean;
  compactSpeechRef: React.RefObject<HTMLDivElement>;
};

export function useCompactGeometryAndGrowth({
  composerAttachments,
  visibleDraft,
  compactInputShellRef,
  compactInputRef,
  compactToolDrawerOpen,
  compactToolDrawerOpenRef,
  compactGrowDirection,
  setCompactGrowDirection,
  compactFrameRef,
  activeAvatarToolId,
  isCompactSurface,
  effectiveCompactChatState,
  compactTextInputVisible,
  compactSpeechRef,
}: CompactGeometryAndGrowthOptions) {
  const [compactInputRows, setCompactInputRows] = useState(1);
  const measureCompactInputRows = useCallback(() => {
    const input = compactInputRef.current;
    if (!input?.value) {
      setCompactInputRows(1);
      return;
    }

    const style = window.getComputedStyle(input);
    const lineHeight = parseFloat(style.lineHeight);
    if (!(lineHeight > 0)) return;
    const padding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    const { height } = input.style;
    const scrollTop = input.scrollTop;
    // Measure at the one-line minimum so a tall input can also shrink.
    input.style.height = '0px';
    const rows = Math.round((input.scrollHeight - padding) / lineHeight);
    input.style.height = height;
    input.scrollTop = scrollTop;
    // 能放字的宽度变了（小加号挪出来时右内边距在过渡）行数会变多：光标在末尾的话跟到最底。
    // 这一步也会被字体加载完、换字体、窗口改宽触发：人用滚轮把草稿翻上去看的时候（不在最底）不拽回来
    if (!input.hasAttribute('data-scroll-bottom')) pinCompactInputToEnd(input);
    setCompactInputRows(Math.max(1, Math.min(5, rows)));
  }, []);

  useLayoutEffect(() => {
    if (compactTextInputVisible) measureCompactInputRows();
    else setCompactInputRows(1);
  }, [compactTextInputVisible, measureCompactInputRows, visibleDraft]);

  useEffect(() => {
    const input = compactInputRef.current;
    if (!compactTextInputVisible || !input) return;
    // 比的是内容框宽度，不是 clientWidth：小加号挪出来时右侧内边距在过渡、输入框本身宽度不变，
    // clientWidth（含内边距）不变，但能放字的宽度变了，要跟着重量行数
    let width = -1;
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver((entries) => {
      const next = entries[entries.length - 1]?.contentRect.width ?? input.clientWidth;
      if (next === width) return;
      width = next;
      measureCompactInputRows();
    });
    observer?.observe(input);
    document.fonts?.addEventListener('loadingdone', measureCompactInputRows);
    window.addEventListener('neko:chat-font-preset-changed', measureCompactInputRows);
    return () => {
      observer?.disconnect();
      document.fonts?.removeEventListener('loadingdone', measureCompactInputRows);
      window.removeEventListener('neko:chat-font-preset-changed', measureCompactInputRows);
    };
  }, [compactTextInputVisible, measureCompactInputRows]);

  useEffect(() => {
    const shell = compactInputShellRef.current;
    if (!isCompactSurface || !shell || typeof ResizeObserver === 'undefined') return;
    let height = shell.offsetHeight;
    const observer = new ResizeObserver(() => {
      if (shell.offsetHeight === height) return;
      height = shell.offsetHeight;
      window.dispatchEvent(new CustomEvent('neko:compact-surface-height-change', { detail: { height } }));
    });
    observer.observe(shell, { box: 'border-box' });
    return () => observer.disconnect();
  }, [isCompactSurface]);

  useEffect(() => {
    if (!isCompactSurface) return;
    const frameId = window.requestAnimationFrame(() => {
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-change'));
    });
    return () => window.cancelAnimationFrame(frameId);
  }, [
    activeAvatarToolId,
    compactGrowDirection,
    compactToolDrawerOpen,
    effectiveCompactChatState,
    isCompactSurface,
  ]);

  // 玻璃往上、往下长高的整段过渡里，可点的范围跟着变：节流着让宿主重新收集上报的矩形（桌面端靠它判断哪里能点）。
  useEffect(() => {
    const frame = compactFrameRef.current;
    if (!isCompactSurface || !frame || typeof ResizeObserver === 'undefined') return undefined;
    let lastAt = 0;
    let trailingTimer = 0;
    const refresh = () => {
      lastAt = Date.now();
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    };
    const observer = new ResizeObserver(() => {
      const elapsed = Date.now() - lastAt;
      if (elapsed >= COMPACT_GEOMETRY_REFRESH_THROTTLE_MS) {
        refresh();
        return;
      }
      if (trailingTimer) return;
      trailingTimer = window.setTimeout(() => {
        trailingTimer = 0;
        refresh();
      }, COMPACT_GEOMETRY_REFRESH_THROTTLE_MS - elapsed);
    });
    observer.observe(frame);
    // 她那一行在条外面（上沿小字）展开、收起时外框和玻璃都不变：也要盯着它
    const speechNode = compactSpeechRef.current;
    if (speechNode) observer.observe(speechNode);
    return () => {
      observer.disconnect();
      if (trailingTimer) window.clearTimeout(trailingTimer);
    };
  }, [isCompactSurface]);

  // 从锚线量起：打字框（输入态）、「点进去打字」的透明按钮（字幕态）底边都钉在锚线上，不跟着玻璃往下长。
  // 外框在网页上不含往下长的那一截、桌面端含，量外框的话附件开着时会把它自己也算成占掉的地方
  const measureCompactSpaceBelow = useCallback(() => {
    const anchorRect = compactFrameRef.current
      ?.querySelector<HTMLElement>('.composer-input, .compact-chat-capsule-button')
      ?.getBoundingClientRect();
    const rect = anchorRect && anchorRect.height > 0 ? anchorRect : compactInputShellRef.current?.getBoundingClientRect();
    if (!rect || !(rect.height > 0)) return Number.POSITIVE_INFINITY;
    const layout = (window as typeof window & {
      __nekoDesktopCompactLayout?: DesktopCompactChoicePlacementLayout | null;
    }).__nekoDesktopCompactLayout;
    const windowY = Number(layout?.windowBounds?.y);
    const workAreaY = Number(layout?.workArea?.y);
    const workAreaHeight = Number(layout?.workArea?.height);
    if (Number.isFinite(windowY) && Number.isFinite(workAreaY) && Number.isFinite(workAreaHeight) && workAreaHeight > 0) {
      return workAreaY + workAreaHeight - (windowY + rect.bottom) - COMPACT_GROW_EDGE_GAP;
    }
    const viewportHeight = window.visualViewport?.height ?? window.innerHeight;
    return viewportHeight - rect.bottom - COMPACT_GROW_EDGE_GAP;
  }, []);

  // 附件从无到有的那一刻定往哪边长（按钮挂着时跟着按钮，不翻）。从 0 算起：从完整模式切过来时紧凑条是带着附件新挂上的，挂上那一下也要量
  const previousCompactAttachmentCountRef = useRef(0);
  useLayoutEffect(() => {
    const previous = previousCompactAttachmentCountRef.current;
    previousCompactAttachmentCountRef.current = composerAttachments.length;
    if (previous > 0 || composerAttachments.length === 0 || compactToolDrawerOpenRef.current) return;
    setCompactGrowDirection(chooseCompactGrowDirection(measureCompactSpaceBelow(), COMPACT_ATTACHMENT_ROW_HEIGHT));
  }, [composerAttachments.length, measureCompactSpaceBelow]);

  return { compactInputRows, measureCompactSpaceBelow };
}
