// 首页上她身边那一列圆钮（麦克风、设置……和小锁）就挨着聊天条的一头。按钮往下挂碰不到它们；
// 下面放不下、往上挂时要让开，不然两边的圆钮叠在一起，都不好点。
// 独立聊天窗、桌面端里这一列不在这个页面上，找不到就是不用让。
import { useLayoutEffect, useState, type RefObject } from 'react';
import { getToolbarInsets, NO_TOOLBAR_INSETS, type ToolbarInsets } from './compactToolbarGeometry';

const SIDE_BUTTONS = '[id$="-floating-buttons"] [id*="-btn-"], [id$="-lock-icon"]';
// 两排挂满加上线，往上最多这么高
const REACH = 210;

export function useCompactToolbarInsets(shellRef: RefObject<HTMLElement | null>, active: boolean, width: number): ToolbarInsets {
  const [insets, setInsets] = useState(NO_TOOLBAR_INSETS);
  useLayoutEffect(() => {
    if (!active) return undefined;
    const measure = () => {
      const bar = shellRef.current?.getBoundingClientRect();
      if (!bar || bar.width === 0) return;
      const obstacles = Array.from(document.querySelectorAll<HTMLElement>(SIDE_BUTTONS))
        .map(element => element.getBoundingClientRect())
        .filter(rect => rect.width > 0 && rect.height > 0 && rect.top < bar.top && rect.bottom > bar.top - REACH);
      const next = getToolbarInsets(bar, obstacles);
      setInsets(current => (current.left === next.left && current.right === next.right ? current : next));
    };
    measure();
    let frame = 0;
    const schedule = () => {
      if (frame) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        measure();
      });
    };
    // 条被挪动、窗口变了；松手那一下是拖完了她（那列圆钮跟着她走）
    const events = ['resize', 'pointerup', 'neko:compact-surface-layout-change'];
    events.forEach(name => window.addEventListener(name, schedule));
    return () => {
      if (frame) window.cancelAnimationFrame(frame);
      events.forEach(name => window.removeEventListener(name, schedule));
    };
  }, [active, shellRef, width]);
  return insets;
}
