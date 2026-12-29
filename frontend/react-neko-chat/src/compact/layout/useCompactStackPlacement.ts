import { useCallback, useEffect, useRef, type RefObject } from 'react';
import { chooseCompactStackSide, COMPACT_STACK_HYSTERESIS } from './compactSurfaceLayout';

const EDGE_MARGIN = 12; // 离窗口边至少留多少
const BELOW_GAP = 12; // 放在下方时离玻璃多远，和 styles.css 里那一节的 12px 一致（放在上方时的间隔在样式表的 --compact-stack-offset 里）
const SIDE_ATTR = 'data-compact-stack-side';
const MUSIC_SIDE_ATTR = 'data-compact-music-side';
const MUSIC_ROOM = 100; // 音乐条在上方要占多高：离条 12 加它自己 88（styles.css 里的默认值）
const VARS = ['--compact-stack-room', '--compact-stack-glass-extra'];

function rootPx(root: HTMLElement, name: string): number {
  return Number.parseFloat(root.style.getPropertyValue(name)) || 0;
}

function clearStackPlacement(root: HTMLElement) {
  root.removeAttribute(SIDE_ATTR);
  root.removeAttribute(MUSIC_SIDE_ATTR);
  VARS.forEach(name => root.style.removeProperty(name));
}

/**
 * 聊天记录整块此刻按剩下的空间最多能有多高：直接读样式表算好的 --compact-stack-cap，音乐条、小字、选项占掉的
 * 都已经扣过，不在这里再算一遍。不含「最多 78% 窗高」那条，那条由 App.tsx 的槽高上限管。
 * 没量过（桌面壳里、条没显示）时不限。
 */
export function getCompactHistoryVisibleCap(): number {
  if (!document.documentElement.hasAttribute(SIDE_ATTR)) return Number.POSITIVE_INFINITY;
  const anchor = document.querySelector('.compact-export-history-anchor');
  const cap = anchor ? Number.parseFloat(window.getComputedStyle(anchor).getPropertyValue('--compact-stack-cap')) : Number.NaN;
  return Number.isFinite(cap) ? cap : Number.POSITIVE_INFINITY;
}

/**
 * 贴着聊天条长出来的东西（聊天记录、导出预览、剧场记录、询问卡、推荐卡）放在条的上方还是下方、最多多高。
 * 写在根节点上，样式表照着摆（styles.css 的「条上方的东西」一节）：
 *   data-compact-stack-side        above / below
 *   data-compact-music-side        音乐条矮，上面还放得下就留在上面；连它也放不下时才跟着到下方
 *   --compact-stack-room           那一侧还剩多高
 *   --compact-stack-glass-extra    玻璃往下多伸了多少（附件），放在下方时要让开
 * 只管网页版。桌面壳里聊天条是单独一个窗口，位置和大小由壳按屏幕算，这里什么都不写，样式走原来的。
 * 返回「重新量一次」：夹在中间的东西（Gal 选项、她那行小字、串门条、挂着的按钮）变了高以后由写它们的那边来叫。
 */
export function useCompactStackPlacement(options: {
  enabled: boolean;
  shellRef: RefObject<HTMLElement>;
  frameRef: RefObject<HTMLElement>;
}): () => void {
  const { enabled, shellRef, frameRef } = options;
  const scheduleRef = useRef<(() => void) | null>(null);
  useEffect(() => {
    const root = document.documentElement;
    if (!enabled || document.body.classList.contains('electron-chat-window')) return undefined;
    let frameId: number | null = null;
    let last = '';

    const update = () => {
      frameId = null;
      const shellRect = shellRef.current?.getBoundingClientRect();
      if (!shellRect || shellRect.height <= 0) return;
      const glassBottom = Math.max(shellRect.bottom, frameRef.current?.getBoundingClientRect().bottom ?? 0);
      const availableAbove = Math.max(0, Math.floor(shellRect.top) - EDGE_MARGIN);
      const availableBelow = Math.max(0, Math.floor(window.innerHeight - glassBottom) - EDGE_MARGIN - BELOW_GAP);
      // 与 compact-surface.css 一致。换边按动画结束时的占用计算，避免过渡期间来回翻。
      const aboveReserve = rootPx(root, '--compact-visit-layer-reserved-block-size')
        + rootPx(root, '--compact-speech-ticker-lift')
        + Math.max(
          rootPx(root, '--compact-tool-hang-reserve') + rootPx(root, '--compact-choice-above-reserve'),
          rootPx(root, '--compact-tool-pop-above-reserve'),
        );
      const belowReserve = Math.max(
        rootPx(root, '--compact-tool-hang-below-reserve') + rootPx(root, '--compact-choice-below-reserve'),
        rootPx(root, '--compact-tool-pop-below-reserve'),
      );
      const side = chooseCompactStackSide({
        current: root.getAttribute(SIDE_ATTR) === 'below' ? 'below' : 'above',
        availableAbove: Math.max(0, availableAbove - aboveReserve),
        availableBelow: Math.max(0, availableBelow - belowReserve),
      });
      const next = [side === 'above' ? availableAbove : availableBelow, Math.max(0, Math.ceil(glassBottom - shellRect.bottom))];
      if (root.getAttribute(SIDE_ATTR) !== side) root.setAttribute(SIDE_ATTR, side);
      const musicNeeds = MUSIC_ROOM + (root.getAttribute(MUSIC_SIDE_ATTR) === 'below' ? COMPACT_STACK_HYSTERESIS : 0);
      const musicSide = side === 'below' && availableAbove - aboveReserve < musicNeeds ? 'below' : 'above';
      if (root.getAttribute(MUSIC_SIDE_ATTR) !== musicSide) root.setAttribute(MUSIC_SIDE_ATTR, musicSide);
      VARS.forEach((name, index) => {
        const value = `${next[index]}px`;
        if (root.style.getPropertyValue(name) !== value) root.style.setProperty(name, value);
      });
      // 能用的高度变了：聊天记录要重新钉到最新一条（不然变矮时最新那条的下半截被裁掉），宿主要重算点得到的区域
      const signature = [side, musicSide, ...next, side === 'above' ? aboveReserve : belowReserve].join(' ');
      if (signature === last) return;
      last = signature;
      window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    };
    const schedule = () => {
      if (frameId === null) frameId = window.requestAnimationFrame(update);
    };

    scheduleRef.current = schedule;
    schedule();
    window.addEventListener('resize', schedule);
    window.addEventListener('neko:compact-surface-layout-change', schedule);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(schedule);
    if (shellRef.current) observer?.observe(shellRef.current);
    if (frameRef.current) observer?.observe(frameRef.current);
    return () => {
      scheduleRef.current = null;
      if (frameId !== null) window.cancelAnimationFrame(frameId);
      window.removeEventListener('resize', schedule);
      window.removeEventListener('neko:compact-surface-layout-change', schedule);
      observer?.disconnect();
      clearStackPlacement(root);
    };
  }, [enabled, frameRef, shellRef]);
  return useCallback(() => scheduleRef.current?.(), []);
}
