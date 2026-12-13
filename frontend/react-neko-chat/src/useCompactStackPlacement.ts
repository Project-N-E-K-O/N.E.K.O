import { useCallback, useEffect, useRef, type RefObject } from 'react';
import { chooseCompactStackSide } from './compactSurfaceLayout';

const EDGE_MARGIN = 12; // 离窗口边至少留多少
const BELOW_GAP = 12; // 放在下方时离玻璃多远，和 styles.css 里那一节的 12px 一致（放在上方时的间隔在样式表的 --compact-stack-offset 里）
const SIDE_ATTR = 'data-compact-stack-side';
const VARS = ['--compact-stack-room', '--compact-stack-glass-extra'];

// 样式表里夹在条和这些东西之间的那几样，各占多高（都写在根节点上）
const ABOVE_RESERVES = ['--compact-visit-layer-reserved-block-size', '--compact-speech-ticker-lift', '--compact-choice-above-reserve'];
const BELOW_RESERVES = ['--compact-choice-below-reserve'];

function sumRootPx(root: HTMLElement, names: string[]): number {
  return names.reduce((sum, name) => sum + (Number.parseFloat(root.style.getPropertyValue(name)) || 0), 0);
}

function clearStackPlacement(root: HTMLElement) {
  root.removeAttribute(SIDE_ATTR);
  VARS.forEach(name => root.style.removeProperty(name));
}

/** 放这些东西的那一侧还剩多高（离窗口边的留白已经扣掉）；没量过（桌面壳里、条没显示）时不限 */
export function getCompactStackRoom(): number {
  const room = Number.parseFloat(document.documentElement.style.getPropertyValue('--compact-stack-room'));
  return Number.isFinite(room) ? room : Number.POSITIVE_INFINITY;
}

/**
 * 贴着聊天条长出来的东西（聊天记录、导出预览、剧场记录、询问卡、推荐卡）放在条的上方还是下方、最多多高。
 * 写在根节点上，样式表照着摆（styles.css 的「条上方的东西」一节）：
 *   data-compact-stack-side        above / below
 *   --compact-stack-room           那一侧还剩多高
 *   --compact-stack-glass-extra    玻璃往下多伸了多少（附件、抽屉），放在下方时要让开
 * 只管网页版。桌面壳里聊天条是单独一个窗口，位置和大小由壳按屏幕算，这里什么都不写，样式走原来的。
 * 返回「重新量一次」：Gal 选项换了边、变了高以后由它那边来叫。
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

    const update = () => {
      frameId = null;
      const shellRect = shellRef.current?.getBoundingClientRect();
      if (!shellRect || shellRect.height <= 0) return;
      const glassBottom = Math.max(shellRect.bottom, frameRef.current?.getBoundingClientRect().bottom ?? 0);
      const availableAbove = Math.max(0, Math.floor(shellRect.top) - EDGE_MARGIN);
      const availableBelow = Math.max(0, Math.floor(window.innerHeight - glassBottom) - EDGE_MARGIN - BELOW_GAP);
      const side = chooseCompactStackSide({
        current: root.getAttribute(SIDE_ATTR) === 'below' ? 'below' : 'above',
        availableAbove: Math.max(0, availableAbove - sumRootPx(root, ABOVE_RESERVES)),
        availableBelow: Math.max(0, availableBelow - sumRootPx(root, BELOW_RESERVES)),
      });
      const next = [side === 'above' ? availableAbove : availableBelow, Math.max(0, Math.ceil(glassBottom - shellRect.bottom))];
      if (root.getAttribute(SIDE_ATTR) !== side) root.setAttribute(SIDE_ATTR, side);
      VARS.forEach((name, index) => {
        const value = `${next[index]}px`;
        if (root.style.getPropertyValue(name) !== value) root.style.setProperty(name, value);
      });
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
