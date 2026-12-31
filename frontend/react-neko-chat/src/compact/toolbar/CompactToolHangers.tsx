// compact 聊天条的按钮：一颗颗圆钮挂在条的外面（下面放得下往下挂，放不下往上）。点右边的加号展开、收起。
// 晴窗里圆钮吊在她从毛线球里抽出的一根线上，星辉里头顶各有一颗星，连成星图；两个主题同一副骨架（compactToolbarGeometry.ts）。
// 末尾的小加号进「整理」：点一颗拿掉，拖动换位置，候选面板里点一下放上去；键盘能做同样的事。
//
// 动效只用样式里的动画、过渡和 element.animate，没有逐帧循环；开了「减少动效」直接到位。
//
// 类名 compact-input-tool-item-<id>、composer-tool-btn 不要改：新手引导、主题包、桌面壳按它们找按钮。
// 桌面端靠页面上报的矩形判断哪里能点：每颗圆钮、小加号、候选面板各带 data-compact-hit-region，圆钮之间的空隙不报，能点穿。
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from 'react';
import CompactToolHangerArt, { type CompactToolHangerPhase } from './CompactToolHangerArt';
import {
  CompactToolPopover,
  type CompactToolPopoverCloseReason,
  type CompactToolPopoverReserve,
  type CompactToolPopoverSpec,
} from './CompactToolPopover';
import { prefersReducedMotion, readCompactEasing, readCompactMotionMs } from '../compactMotion';
import {
  findNearestToolbarSlot,
  getStarPath,
  getToolbarRehangPath,
  getToolbarStagger,
  getToolbarSwing,
  TOOLBAR_HANG_LENGTH,
  TOOLBAR_LINK_LENGTH,
  TOOLBAR_ORB_SIZE,
  TOOLBAR_PLUS_SIZE,
  type CompactToolbarLayout,
  type ToolbarPoint,
  type ToolbarSlot,
} from './compactToolbarGeometry';
import { COMPACT_TOOLBAR_MAX_ITEMS, isCompactPluginItemId, type CompactToolbarItemId } from './compactToolbarItems';
import { i18n } from '../../i18n';
import { NekoIcon, type NekoIconName } from '../../ui/NekoIcon';

export type CompactToolbarEntry = {
  id: CompactToolbarItemId;
  // 内置的用线描图标；自己做的道具用它自己的图；插件复用插件管理共享贴纸
  icon?: NekoIconName;
  imageUrl?: string;
  customArt?: ReactNode;
  // 名字牌、候选格子里的短名
  label: string;
  ariaLabel: string;
  isProp: boolean;
  isPlugin?: boolean;
  // 开关型的开着没有、道具拿着没有；一次性的不给
  pressed?: boolean;
  // 异步执行中或需要控制台处理的轻态提示
  busy?: boolean;
  attention?: boolean;
  // 候选面板搜索匹配文本（短名 + 插件 ID + 简介）
  searchText?: string;
  // 带小面板的按钮声明 hasPopup，方便读屏与展开态
  hasPopup?: boolean;
  disabled?: boolean;
  extraClassName?: string;
  onActivate: (event: ReactMouseEvent<HTMLButtonElement>) => void;
  onContextMenu?: (event: ReactMouseEvent<HTMLButtonElement>) => void;
  onConfigureMode?: (fromKeyboard: boolean) => void;
};

export type CompactToolbarHint = { key: number; text: string; warn: boolean };
type Hint = CompactToolbarHint;

type CompactToolHangersProps = {
  open: boolean;
  layout: CompactToolbarLayout;
  // 玻璃顶边在锚线上面多少（负数）：往下挂时候选面板贴着它的上面
  glassTop: number;
  entries: ReadonlyMap<CompactToolbarItemId, CompactToolbarEntry>;
  // 摆着的（含条太窄收起来的），按先后
  ids: ReadonlyArray<CompactToolbarItemId>;
  // 没摆上去的
  candidates: ReadonlyArray<CompactToolbarItemId>;
  heldId: CompactToolbarItemId | null;
  editing: boolean;
  // 引导开着、输入区禁用时不让整理
  editable: boolean;
  focusFirstOnOpen: () => boolean;
  onIdsChange: (ids: CompactToolbarItemId[]) => void;
  onEditingChange: (editing: boolean) => void;
  onManageProps: (anchor: DOMRect) => void;
  popover?: CompactToolPopoverSpec | null;
  onPopoverClose?: (reason: CompactToolPopoverCloseReason) => void;
  onPopoverReserveChange?: (reserve: CompactToolPopoverReserve) => void;
  externalHint?: CompactToolbarHint | null;
};

const TAIL = '__tail';
const DRAG_THRESHOLD = 5;
// 刚拿掉一颗的那一小会儿不接第二下：后面的会滑过来补位，双击的第二下会落在补上来的那颗身上
const REMOVE_DEDUPE_MS = 350;
const HINT_MS = 2600;
const NUDGE_MS = 900;

type Placement = { x: number; y: number; animation: Animation | null };
// 怎么去落点。不给是直接到位；'follow' 是只换落点（正滑着的接着滑完）；其余是滑过去
type Glide = {
  // 从哪儿出发；不给就是它此刻在的地方
  from?: ToolbarPoint;
  // 换排的那一颗走弧线
  arc?: boolean;
  slow?: boolean;
  delay?: number;
  // 路上把吊线收起来、压在别的上面
  flying?: boolean;
  landed?: () => void;
};
// 换排的几颗一颗比一颗晚多少出发
const REHANG_STEP_MS = 45;

// 提示条的字折成两行时，把这段字收到最宽那一行的宽度。不收的话提示条一直是最大宽度，右边空出一大块
function fitHintText(node: HTMLSpanElement | null) {
  if (!node) return;
  const range = document.createRange();
  // jsdom 里没有这个方法
  if (typeof range.getBoundingClientRect !== 'function') return;
  range.selectNodeContents(node);
  const lines = Math.ceil(range.getBoundingClientRect().width);
  if (lines > 0 && lines < node.offsetWidth - 1) node.style.width = `${lines}px`;
}
type DragState = {
  id: CompactToolbarItemId;
  pointerId: number;
  startX: number;
  startY: number;
  grabX: number;
  grabY: number;
  active: boolean;
  out: boolean;
  original: CompactToolbarItemId[];
  release: (() => void) | null;
};
type DesktopLayout = {
  workArea?: { x?: number; y?: number; width?: number; height?: number } | null;
  windowBounds?: { x?: number; y?: number } | null;
} | null;

const px = (value: number) => `${Math.round(value * 10) / 10}px`;

// 滑动播的是「离落点还差多少」，叠在落点上：用户拉着条的边时落点每一帧都在变，滑到一半不用从头来。
// 老浏览器不认叠加，退回成写死起止位置的滑动，落点一变就直接到位
const CAN_GLIDE_ON_TOP = typeof KeyframeEffect !== 'undefined' && 'composite' in KeyframeEffect.prototype;

function readTranslate(node: HTMLElement): ToolbarPoint | null {
  const value = window.getComputedStyle(node).translate;
  if (!value || value === 'none') return null;
  const [x, y = 0] = value.split(' ').map(part => Number.parseFloat(part));
  return Number.isFinite(x) && Number.isFinite(y) ? { x, y } : null;
}

// 飞的是一张替身，真的那一颗当场没了
function makeGhost(button: HTMLElement): HTMLElement {
  const node = button.cloneNode(true) as HTMLElement;
  node.className = 'compact-tool-orb compact-tool-ghost';
  node.setAttribute('aria-hidden', 'true');
  node.removeAttribute('aria-pressed');
  node.removeAttribute('data-compact-hit-region');
  node.tabIndex = -1;
  return node;
}

// 屏幕（桌面端是工作区）的边在页面坐标里是多少。桌面端的窗口会跟着内容长大，不能拿现在的窗口边当界
function getScreenBounds(): { left: number; top: number; right: number; bottom: number } {
  const layout = (window as typeof window & { __nekoDesktopCompactLayout?: DesktopLayout }).__nekoDesktopCompactLayout;
  const area = layout?.workArea;
  const origin = layout?.windowBounds;
  const values = [area?.x, area?.y, area?.width, area?.height, origin?.x, origin?.y].map(Number);
  if (values.every(Number.isFinite) && values[2] > 0 && values[3] > 0) {
    const [x, y, width, height, windowX, windowY] = values;
    return { left: x - windowX, top: y - windowY, right: x - windowX + width, bottom: y - windowY + height };
  }
  return {
    left: 0,
    top: 0,
    right: window.visualViewport?.width ?? window.innerWidth,
    bottom: window.visualViewport?.height ?? window.innerHeight,
  };
}

// 桌面端拖着圆钮经过空隙时，壳会按「空隙能点穿」把窗口切成不接鼠标，拖到一半就断了。拖的这一段借用宿主那套
// 「整窗接鼠标」的租约（定义在 frontend/app-shell/src/chat-host/visit-chat.ts），松手就还
function acquireWindowPointerLease(): (() => void) | null {
  const acquire = (window as typeof window & { __nekoAcquireForceInteractiveLease?: () => () => void })
    .__nekoAcquireForceInteractiveLease;
  try {
    return typeof acquire === 'function' ? acquire() : null;
  } catch {
    return null;
  }
}

// 圆钮里的图标是入口图标（晴窗剪纸、星辉细线）。圆钮的「开着」「拿在手上」写在 is-active / is-held-prop 上，
// 样式库认不到这两种状态，要图标自己换画法：拿在手上是整颗点亮，传 mono 收成一个颜色；
// 开关开着是「保持」（底还是浅的），传 deep 只把纸压深、粉色照旧。停用靠按钮的 :disabled，样式库自己认
function EntryArt({ entry, className, mono = false, deep = false }: { entry: CompactToolbarEntry; className: string; mono?: boolean; deep?: boolean }) {
  const [failedUrl, setFailedUrl] = useState('');
  if (entry.customArt) {
    return (
      <span className={`${className} compact-tool-custom-art`} aria-hidden="true">
        {entry.customArt}
      </span>
    );
  }
  if (entry.imageUrl && failedUrl !== entry.imageUrl) {
    return (
      <span className={`${className} compact-tool-photo`} aria-hidden="true">
        <img src={entry.imageUrl} alt="" draggable={false} onError={() => setFailedUrl(entry.imageUrl ?? '')} />
      </span>
    );
  }
  const state = mono ? ' nk-icon--mono' : deep ? ' nk-icon--deep' : '';
  return <NekoIcon name={entry.icon ?? 'props'} entry className={`${className}${state}`} />;
}

export default function CompactToolHangers({
  open,
  layout: liveLayout,
  glassTop,
  entries,
  ids,
  candidates,
  heldId,
  editing,
  editable,
  focusFirstOnOpen,
  onIdsChange,
  onEditingChange,
  onManageProps,
  popover = null,
  onPopoverClose,
  onPopoverReserveChange,
  externalHint = null,
}: CompactToolHangersProps) {
  // ── 展开、收起 ──
  const [phase, setPhase] = useState<CompactToolHangerPhase>(open ? 'open' : 'closed');
  const [previousOpen, setPreviousOpen] = useState(open);
  if (previousOpen !== open) {
    setPreviousOpen(open);
    const still = prefersReducedMotion();
    setPhase(open ? (still ? 'open' : 'opening') : (phase === 'closed' || still ? 'closed' : 'closing'));
  }
  const cols = liveLayout.cols;
  useEffect(() => {
    if (phase === 'opening') {
      const total = readCompactMotionMs('--nk-t-hang-in', 1300)
        + (getToolbarStagger(cols, cols) + 1) * readCompactMotionMs('--nk-hang-step', 75)
        + readCompactMotionMs('--nk-hang-wait', 220) + 60;
      const timer = window.setTimeout(() => setPhase(current => (current === 'opening' ? 'open' : current)), total);
      return () => window.clearTimeout(timer);
    }
    if (phase === 'closing') {
      const timer = window.setTimeout(
        () => setPhase(current => (current === 'closing' ? 'closed' : current)),
        readCompactMotionMs('--nk-t-hang-close', 640),
      );
      return () => window.clearTimeout(timer);
    }
    return undefined;
    // 展开途中加减一颗不重新计时
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase]);

  // 收起的路上停在收起那一刻的样子：附件冒出来、条变了都不跟着挪
  const lastOpenRef = useRef({ layout: liveLayout, ids, glassTop });
  if (open) lastOpenRef.current = { layout: liveLayout, ids, glassTop };
  const layout = open ? liveLayout : lastOpenRef.current.layout;

  // 拖着的时候的先后。松手才交出去
  const [dragIds, setDragIds] = useState<ReadonlyArray<CompactToolbarItemId> | null>(null);
  const [dragging, setDragging] = useState<{ id: CompactToolbarItemId; out: boolean } | null>(null);
  const order = dragIds ?? (open ? ids : lastOpenRef.current.ids);
  const shownIds = order.slice(0, layout.count);
  const stowedIds = order.slice(layout.count);
  const visible = phase !== 'closed';
  const canRemove = order.length > 1;

  const rootRef = useRef<HTMLDivElement | null>(null);
  const hangersRef = useRef<HTMLDivElement | null>(null);
  const trayRef = useRef<HTMLDivElement | null>(null);
  const floatRef = useRef<HTMLDivElement | null>(null);
  const ghostLayerRef = useRef<HTMLDivElement | null>(null);
  const nodesRef = useRef(new Map<string, HTMLDivElement>());
  const placementsRef = useRef(new Map<string, Placement>());
  const dragRef = useRef<DragState | null>(null);
  const suppressClickRef = useRef(false);
  const lastRemovalRef = useRef(0);
  const pendingFlyInRef = useRef<{ id: CompactToolbarItemId; from: DOMRect } | null>(null);
  const pendingGhostRef = useRef<{ id: CompactToolbarItemId; from: DOMRect; node: HTMLElement } | null>(null);
  const pendingFocusRef = useRef<string | null>(null);

  // ── 一句提示：至少留一个、满了、拿着什么、插件一键执行结果 ──
  const [hint, setHint] = useState<Hint | null>(null);
  const hintKeyRef = useRef(0);
  const showHint = useCallback((text: string, warn: boolean) => {
    hintKeyRef.current += 1;
    setHint({ key: hintKeyRef.current, text, warn });
  }, []);
  const externalHintKey = externalHint?.key ?? null;
  const lastExternalHintKeyRef = useRef<number | null>(null);
  useEffect(() => {
    if (!externalHint || externalHintKey === null || lastExternalHintKeyRef.current === externalHintKey) return;
    lastExternalHintKeyRef.current = externalHintKey;
    showHint(externalHint.text, externalHint.warn);
  }, [externalHint, externalHintKey, showHint]);
  const hintKey = hint?.key ?? null;
  useEffect(() => {
    if (hintKey === null) return undefined;
    const timer = window.setTimeout(() => setHint(current => (current?.key === hintKey ? null : current)), HINT_MS);
    return () => window.clearTimeout(timer);
  }, [hintKey]);
  // ── 刚刚拿起来的那一下：只在亲手点的那一刻播 ──
  const [justLit, setJustLit] = useState(false);
  useEffect(() => {
    if (open) return;
    setHint(null);
    // 一秒内收起又打开：里面的东西是重新挂上的，不清掉会再播一遍
    setJustLit(false);
  }, [open]);
  const pickedByHandRef = useRef(false);
  const previousHeldRef = useRef(heldId);
  useEffect(() => {
    if (previousHeldRef.current === heldId) return undefined;
    previousHeldRef.current = heldId;
    const byHand = pickedByHandRef.current;
    pickedByHandRef.current = false;
    if (!heldId || !byHand) {
      setJustLit(false);
      setHint(current => (current?.warn === false ? null : current));
      return undefined;
    }
    const name = entries.get(heldId)?.label ?? '';
    showHint(i18n('chat.toolbarPropHeld', '{{name}}: click her, Esc to put it down', { name }), false);
    if (prefersReducedMotion()) return undefined;
    setJustLit(true);
    const timer = window.setTimeout(() => setJustLit(false), 1000);
    return () => window.clearTimeout(timer);
    // 名字只在拿起来的那一刻读一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [heldId, showHint]);

  // ── 名字牌 ──
  const [tagFor, setTagFor] = useState<string | null>(null);
  const tagRef = useRef<HTMLDivElement | null>(null);
  const hideTag = useCallback((id?: string) => {
    setTagFor(current => (id === undefined || current === id ? null : current));
  }, []);
  useEffect(() => {
    if (!open) hideTag();
  }, [hideTag, open]);

  // ── 把一颗放到该在的地方 ──
  const place = useCallback((key: string, x: number, y: number, glide: Glide | 'follow' | null) => {
    const node = nodesRef.current.get(key);
    if (!node) return;
    const previous = placementsRef.current.get(key);
    const from = glide && glide !== 'follow' ? glide.from : undefined;
    if (!from && previous && previous.x === x && previous.y === y) return;
    const target = `${px(x)} ${px(y)}`;
    if (glide === 'follow' && (CAN_GLIDE_ON_TOP || !previous?.animation)) {
      node.style.translate = target;
      placementsRef.current.set(key, { x, y, animation: previous?.animation ?? null });
      return;
    }
    // 从它此刻在的地方出发：滑到一半又要换地方时不跳
    const start = glide && glide !== 'follow' ? from ?? (previous ? readTranslate(node) ?? previous : null) : null;
    previous?.animation?.cancel();
    node.style.translate = target;
    if (!glide || glide === 'follow' || !start || typeof node.animate !== 'function') {
      node.removeAttribute('data-flying');
      placementsRef.current.set(key, { x, y, animation: null });
      return;
    }
    const dx = start.x - x;
    const dy = start.y - y;
    const path = glide.arc ? getToolbarRehangPath(dx, dy) : [{ x: dx, y: dy }, { x: 0, y: 0 }];
    const animation = node.animate(
      path.map(point => ({
        translate: CAN_GLIDE_ON_TOP ? `${px(point.x)} ${px(point.y)}` : `${px(x + point.x)} ${px(y + point.y)}`,
      })),
      {
        duration: glide.slow ? readCompactMotionMs('--nk-t-slow', 560) : readCompactMotionMs('--nk-t-base', 360),
        easing: readCompactEasing(),
        delay: glide.delay ?? 0,
        fill: 'backwards',
        ...(CAN_GLIDE_ON_TOP ? { composite: 'add' as const } : null),
      },
    );
    placementsRef.current.set(key, { x, y, animation });
    node.toggleAttribute('data-flying', !!glide.flying);
    // 被后来的一次滑动顶掉的不收尾：记号已经归后来的那一次管
    const done = () => {
      const current = placementsRef.current.get(key);
      if (current?.animation !== animation) return false;
      current.animation = null;
      node.removeAttribute('data-flying');
      return true;
    };
    animation.onfinish = () => {
      if (done()) glide.landed?.();
    };
    animation.oncancel = done;
  }, []);

  // 收起时停止这一轮的轻晃，避免快速重开后旧标记重新触发动画，或旧计时器截断新的动画。
  const activeNudgesRef = useRef<Set<() => void> | null>(null);
  useLayoutEffect(() => {
    if (phase !== 'open') return;
    const active = new Set<() => void>();
    activeNudgesRef.current = active;
    return () => {
      activeNudgesRef.current = null;
      active.forEach(stop => stop());
    };
  }, [phase]);

  // 轻晃一次（晴窗；星辉里这个动画是空的，晃的是头顶那颗星）。一串两颗的一起晃
  const nudge = useCallback((col: number) => {
    const root = rootRef.current;
    const active = activeNudgesRef.current;
    if (!root || !active || prefersReducedMotion()) return;
    const targets = root.querySelectorAll<HTMLElement>(`.compact-tool-hanger[data-col="${col}"], .compact-tool-chart-star[data-col="${col}"]`);
    if (Array.from(targets).some(target => target.hasAttribute('data-nudged'))) return;
    targets.forEach(target => target.setAttribute('data-nudged', ''));
    const stop = () => {
      window.clearTimeout(timer);
      targets.forEach(target => target.removeAttribute('data-nudged'));
      active.delete(stop);
    };
    const timer = window.setTimeout(stop, NUDGE_MS);
    active.add(stop);
  }, []);

  // 摆法变了，各归各位。分三种：
  // 一、用户拉着条的边、摆法没变：圆钮贴着条走，不另外滑；
  // 二、条变宽变窄，一排放得下的颗数变了：留在原来那一排的滑过去，换排的那一颗解下来、走一道弧线、重新挂上、晃一下，
  //    放不下的缩进小加号里，放得下了再从小加号里出来；
  // 三、增减、换位置：滑过去。
  const previousLayoutRef = useRef<{
    layout: CompactToolbarLayout;
    shown: ReadonlyArray<CompactToolbarItemId>;
    order: ReadonlyArray<CompactToolbarItemId>;
  } | null>(null);
  const lastButtonsRef = useRef(new Map<string, HTMLElement>());
  useLayoutEffect(() => {
    if (!visible) {
      placementsRef.current.clear();
      lastButtonsRef.current.clear();
      previousLayoutRef.current = null;
      return;
    }
    const before = previousLayoutRef.current;
    previousLayoutRef.current = { layout, shown: shownIds, order };
    const moving = !!before && !prefersReducedMotion();
    const resized = !!before && (before.layout.width !== layout.width
      || before.layout.insets.left !== layout.insets.left || before.layout.insets.right !== layout.insets.right);
    const sameShape = !!before && before.layout.cols === layout.cols && before.shown.join() === shownIds.join();
    const reflow = moving && resized && !sameShape;
    const orbAt = (point: ToolbarPoint) => ({
      // 落在整像素上，边才是利的
      x: Math.round(point.x - TOOLBAR_ORB_SIZE / 2),
      y: Math.round(point.y - TOOLBAR_ORB_SIZE / 2),
    });
    const slow = readCompactMotionMs('--nk-t-slow', 560);

    // 这一回收进小加号里的：替身缩进去
    const layer = ghostLayerRef.current;
    if (moving && before && layer) {
      before.shown.forEach((id) => {
        if (shownIds.includes(id) || !order.includes(id)) return;
        const button = lastButtonsRef.current.get(id);
        const placement = placementsRef.current.get(id);
        if (!button || !placement) return;
        const ghost = makeGhost(button);
        if (typeof ghost.animate !== 'function') return;
        ghost.style.left = px(placement.x);
        ghost.style.top = px(placement.y);
        layer.appendChild(ghost);
        const dx = layout.plus.x - TOOLBAR_ORB_SIZE / 2 - placement.x;
        const dy = layout.plus.y - TOOLBAR_ORB_SIZE / 2 - placement.y;
        const animation = ghost.animate(
          [
            { translate: '0px 0px', scale: 1, opacity: 1 },
            { opacity: 1, offset: 0.6 },
            { translate: `${px(dx)} ${px(dy)}`, scale: 0.4, opacity: 0 },
          ],
          { duration: slow, easing: readCompactEasing() },
        );
        const done = () => ghost.remove();
        animation.onfinish = done;
        animation.oncancel = done;
      });
    }

    let turn = 0;
    layout.slots.forEach((slot) => {
      const id = shownIds[slot.index];
      if (!id || dragRef.current?.active && dragRef.current.id === id) return;
      const { x, y } = orbAt(slot);
      if (!moving || !before) {
        place(id, x, y, null);
        return;
      }
      const was = before.shown.indexOf(id);
      if (was < 0) {
        // 原来收在小加号里的：从小加号里出来（从候选面板点回来的那一颗另有一段飞行，不在这儿管）
        const node = nodesRef.current.get(id);
        if (!before.order.includes(id) || pendingFlyInRef.current?.id === id || !node || typeof node.animate !== 'function') {
          place(id, x, y, null);
          return;
        }
        place(id, x, y, { from: orbAt(before.layout.plus), slow: true, flying: true, landed: () => nudge(slot.col) });
        node.animate(
          [{ scale: 0.4, opacity: 0 }, { opacity: 1, offset: 0.4 }, { scale: 1, opacity: 1 }],
          { duration: slow, easing: readCompactEasing() },
        );
        return;
      }
      if (reflow && before.layout.slots[was]?.row !== slot.row) {
        place(id, x, y, { arc: true, slow: true, flying: true, delay: turn * REHANG_STEP_MS, landed: () => nudge(slot.col) });
        turn += 1;
        return;
      }
      place(id, x, y, resized && sameShape ? 'follow' : {});
    });
    place(
      TAIL,
      Math.round(layout.plus.x - TOOLBAR_PLUS_SIZE / 2),
      Math.round(layout.plus.y - TOOLBAR_PLUS_SIZE / 2),
      !moving ? null : resized && sameShape ? 'follow' : {},
    );
    placementsRef.current.forEach((_placement, key) => {
      if (!nodesRef.current.has(key)) placementsRef.current.delete(key);
    });
    lastButtonsRef.current.clear();
    shownIds.forEach((id) => {
      const button = nodesRef.current.get(id)?.querySelector<HTMLElement>('button');
      if (button) lastButtonsRef.current.set(id, button);
    });
  });

  // 从候选面板飞到线上；从线上飞回候选面板（飞的是一张替身，真的那一颗当场收起）
  useLayoutEffect(() => {
    const flyIn = pendingFlyInRef.current;
    pendingFlyInRef.current = null;
    const origin = rootRef.current?.getBoundingClientRect();
    if (flyIn && origin && !prefersReducedMotion()) {
      const node = nodesRef.current.get(flyIn.id);
      const placement = placementsRef.current.get(flyIn.id);
      if (node && placement) {
        const inset = (TOOLBAR_ORB_SIZE - flyIn.from.width) / 2;
        place(flyIn.id, placement.x, placement.y, {
          from: { x: flyIn.from.left - origin.left - inset, y: flyIn.from.top - origin.top - inset },
          slow: true,
          flying: true,
          landed: () => nudge(Number(node.getAttribute('data-col'))),
        });
      }
    }
    const ghost = pendingGhostRef.current;
    pendingGhostRef.current = null;
    const layer = ghostLayerRef.current;
    if (ghost && origin && layer && !prefersReducedMotion() && typeof ghost.node.animate === 'function') {
      const cell = trayRef.current?.querySelector<HTMLElement>(`[data-tray-id="${ghost.id}"]`);
      const target = cell?.querySelector<HTMLElement>('.compact-tool-tray-orb')?.getBoundingClientRect();
      if (cell && target) {
        ghost.node.style.left = px(ghost.from.left - origin.left);
        ghost.node.style.top = px(ghost.from.top - origin.top);
        layer.appendChild(ghost.node);
        cell.setAttribute('data-incoming', '');
        const dx = target.left + target.width / 2 - (ghost.from.left + ghost.from.width / 2);
        const dy = target.top + target.height / 2 - (ghost.from.top + ghost.from.height / 2);
        const animation = ghost.node.animate(
          [{ translate: '0px 0px', scale: 1 }, { translate: `${px(dx)} ${px(dy)}`, scale: target.width / ghost.from.width }],
          { duration: readCompactMotionMs('--nk-t-slow', 560), easing: readCompactEasing() },
        );
        const done = () => {
          ghost.node.remove();
          cell.removeAttribute('data-incoming');
        };
        animation.onfinish = done;
        animation.oncancel = done;
      }
    }
    const focusKey = pendingFocusRef.current;
    if (focusKey) {
      pendingFocusRef.current = null;
      nodesRef.current.get(focusKey)?.querySelector('button')?.focus({ preventScroll: true });
    }
  });

  // ── 增减、换位置 ──
  const removeItem = (id: CompactToolbarItemId, byKeyboard: boolean) => {
    const index = order.indexOf(id);
    if (index < 0) return;
    if (!canRemove) {
      showHint(i18n('chat.toolbarKeepOne', 'Keep at least one'), true);
      return;
    }
    const button = nodesRef.current.get(id)?.querySelector<HTMLElement>('button');
    if (button) pendingGhostRef.current = { id, from: button.getBoundingClientRect(), node: makeGhost(button) };
    const next = order.filter(candidate => candidate !== id);
    // 键盘拿掉的：焦点落到补上来的那颗
    if (byKeyboard) pendingFocusRef.current = next[Math.min(index, Math.min(next.length, layout.capacity * 2) - 1)] ?? TAIL;
    lastRemovalRef.current = Date.now();
    hideTag(id);
    onIdsChange(next);
  };
  const addItem = (id: CompactToolbarItemId, cell: HTMLElement, byKeyboard: boolean) => {
    // 面板正在退下去：看着还在，但已经不在整理了
    if (!trayOpen) return;
    const from = cell.querySelector('.compact-tool-tray-orb')?.getBoundingClientRect();
    if (from) pendingFlyInRef.current = { id, from };
    const next = order.filter(candidate => candidate !== id);
    if (next.length >= COMPACT_TOOLBAR_MAX_ITEMS) {
      pendingFlyInRef.current = null;
      showHint(i18n('chat.toolbarFull', 'Up to {{count}}. Take one off first', { count: String(COMPACT_TOOLBAR_MAX_ITEMS) }), true);
      return;
    }
    // 点了就要露出来：接在后面；条太窄、后面已经露不出来的，摆在看得见的最后一个位置，原来在那儿的往后让（收进小加号）
    next.splice(layout.capacity * 2 - 1, 0, id);
    // 键盘摆上去的：这一格就没了，焦点落到刚挂上的那颗，接着能用方向键挪
    if (byKeyboard) pendingFocusRef.current = id;
    onIdsChange(next);
  };
  const moveItem = (id: CompactToolbarItemId, target: number) => {
    const index = order.indexOf(id);
    if (index < 0 || target < 0 || target >= layout.count || target === index) return;
    const next = order.filter(candidate => candidate !== id);
    next.splice(target, 0, id);
    pendingFocusRef.current = id;
    onIdsChange(next);
  };

  const handleOrbClick = (entry: CompactToolbarEntry, event: ReactMouseEvent<HTMLButtonElement>) => {
    if (suppressClickRef.current) {
      suppressClickRef.current = false;
      event.preventDefault();
      return;
    }
    if (editing) {
      if (Date.now() - lastRemovalRef.current < REMOVE_DEDUPE_MS) return;
      removeItem(entry.id, event.detail === 0);
      return;
    }
    if (entry.isProp) pickedByHandRef.current = true;
    entry.onActivate(event);
  };
  const handleOrbKeyDown = (slot: ToolbarSlot, id: CompactToolbarItemId, event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (!editing) return;
    if (event.key === 'Delete' || event.key === 'Backspace') {
      event.preventDefault();
      removeItem(id, true);
      return;
    }
    const step = event.key === 'ArrowLeft' ? -1
      : event.key === 'ArrowRight' ? 1
        : event.key === 'ArrowUp' ? -layout.cols
          : event.key === 'ArrowDown' ? layout.cols
            : 0;
    if (!step) return;
    event.preventDefault();
    moveItem(id, slot.index + step);
  };

  // ── 拖动换位置（只在整理时）。拖出去松手回原位 ──
  const orderRef = useRef(order);
  orderRef.current = order;
  const layoutRef = useRef(layout);
  layoutRef.current = layout;
  const onIdsChangeRef = useRef(onIdsChange);
  onIdsChangeRef.current = onIdsChange;
  const finishDrag = useCallback((commit: boolean) => {
    const drag = dragRef.current;
    if (!drag) return;
    dragRef.current = null;
    drag.release?.();
    if (!drag.active) return;
    // 松手时浏览器补发的那一下点击不算「拿掉」
    suppressClickRef.current = true;
    window.setTimeout(() => { suppressClickRef.current = false; }, 60);
    const next = commit && !drag.out ? orderRef.current : drag.original;
    setDragging(null);
    setDragIds(null);
    if (next.join() !== drag.original.join()) onIdsChangeRef.current([...next]);
  }, []);
  const startDrag = (id: CompactToolbarItemId, event: ReactPointerEvent<HTMLDivElement>) => {
    if (!editing || dragRef.current || (event.pointerType === 'mouse' && event.button !== 0)) return;
    const node = nodesRef.current.get(id);
    if (!node) return;
    const rect = node.getBoundingClientRect();
    let releaseLease: (() => void) | null = null;
    const move = (moveEvent: PointerEvent) => {
      const drag = dragRef.current;
      const root = rootRef.current;
      if (!drag || !root || moveEvent.pointerId !== drag.pointerId) return;
      if (!drag.active) {
        if (Math.hypot(moveEvent.clientX - drag.startX, moveEvent.clientY - drag.startY) < DRAG_THRESHOLD) return;
        drag.active = true;
        releaseLease = acquireWindowPointerLease();
        hideTag();
        setDragging({ id, out: false });
      }
      moveEvent.preventDefault();
      const origin = root.getBoundingClientRect();
      const x = moveEvent.clientX - drag.grabX - origin.left;
      const y = moveEvent.clientY - drag.grabY - origin.top;
      placementsRef.current.get(id)?.animation?.cancel();
      placementsRef.current.set(id, { x, y, animation: null });
      node.style.translate = `${px(x)} ${px(y)}`;
      const nearest = findNearestToolbarSlot(layoutRef.current, { x: x + TOOLBAR_ORB_SIZE / 2, y: y + TOOLBAR_ORB_SIZE / 2 });
      const out = nearest < 0;
      if (out !== drag.out) {
        drag.out = out;
        setDragging({ id, out });
      }
      const current = orderRef.current;
      if (out) {
        // 离哪一格都远：别的先回原样
        if (current.join() !== drag.original.join()) setDragIds(drag.original);
        return;
      }
      if (nearest !== current.indexOf(id)) {
        const next = current.filter(candidate => candidate !== id);
        next.splice(nearest, 0, id);
        setDragIds(next);
      }
    };
    const up = (upEvent: PointerEvent) => {
      if (upEvent.pointerId === dragRef.current?.pointerId) finishDrag(upEvent.type === 'pointerup');
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    window.addEventListener('pointercancel', up);
    dragRef.current = {
      id,
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      grabX: event.clientX - rect.left,
      grabY: event.clientY - rect.top,
      active: false,
      out: false,
      original: [...order],
      release: () => {
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', up);
        window.removeEventListener('pointercancel', up);
        releaseLease?.();
      },
    };
  };
  // 整理退出、收起、卸载时还拖着：放手，回原位
  useEffect(() => {
    if (!editing || !open) finishDrag(false);
  }, [editing, finishDrag, open]);
  useEffect(() => () => finishDrag(false), [finishDrag]);

  // ── 键盘打开：焦点直接放进来（这一串在页面顺序上排在开关前面，往后 Tab 走不进去） ──
  useEffect(() => {
    if (!open || !focusFirstOnOpen()) return;
    hangersRef.current?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus({ preventScroll: true });
  }, [focusFirstOnOpen, open]);

  const popoverOpen = open && !editing && popover !== null;
  const activePopoverId = popoverOpen && popover ? popover.id : null;
  useEffect(() => {
    if (!popoverOpen) return;
    hideTag();
    setHint(null);
  }, [hideTag, popoverOpen]);

  // ── 候选面板、提示条的位置 ──
  const trayOpen = open && editing && !popoverOpen;
  const [trayMounted, setTrayMounted] = useState(false);
  const [trayQuery, setTrayQuery] = useState('');
  if (trayOpen && !trayMounted) setTrayMounted(true);
  useEffect(() => {
    if (trayOpen) return undefined;
    setTrayQuery('');
    if (!trayMounted) return undefined;
    const timer = window.setTimeout(() => setTrayMounted(false), readCompactMotionMs('--nk-t-fast', 200));
    return () => window.clearTimeout(timer);
  }, [trayMounted, trayOpen]);
  // 退出整理时焦点还在面板里（按了 Esc）：面板一会儿就没了，焦点交回末尾那颗。整串一起收的由 App 交回开关
  useLayoutEffect(() => {
    if (trayOpen || !open || !trayRef.current?.contains(document.activeElement)) return;
    nodesRef.current.get(TAIL)?.querySelector('button')?.focus({ preventScroll: true });
  }, [open, trayOpen]);
  // 贴在最上面那一样东西的上面：往上挂时是那一串，往下挂时是玻璃顶边
  const floatEdge = layout.direction === 'up' ? layout.highest : (open ? glassTop : lastOpenRef.current.glassTop);
  useLayoutEffect(() => {
    const float = floatRef.current;
    const root = rootRef.current;
    if (!float || !root) return;
    const bounds = getScreenBounds();
    const origin = root.getBoundingClientRect();
    const above = origin.top + floatEdge - 14 - (bounds.top + 8);
    const below = bounds.bottom - 8 - (origin.top + Math.max(layout.box.top + layout.box.height, 0) + 4);
    // 上面窄到连两行都放不下、下面更宽敞时，改放到下面
    const side = above < 190 && below > above ? 'below' : 'above';
    float.setAttribute('data-side', side);
    float.style.setProperty('--hang-float-room', px(Math.max(120, side === 'above' ? above : below)));
    float.style.setProperty('--hang-float-max-w', px(Math.max(160, bounds.right - bounds.left - 16)));
    // 右边和条的右边对齐（首页上不盖住她身边那列圆钮）；条窄、靠边时往里让，不出屏幕
    float.style.setProperty('--hang-float-shift', '0px');
    const rect = float.getBoundingClientRect();
    const shift = Math.max(0, bounds.left + 8 - rect.left) - Math.max(0, rect.right - (bounds.right - 8));
    float.style.setProperty('--hang-float-shift', px(shift));
  });

  // 候选面板里留下来的几格：从原来的地方滑到新地方
  const trayRectsRef = useRef(new Map<string, DOMRect>());
  useLayoutEffect(() => {
    const tray = trayRef.current;
    const next = new Map<string, DOMRect>();
    if (tray && trayOpen) {
      const base = tray.getBoundingClientRect();
      tray.querySelectorAll<HTMLElement>('[data-tray-id]').forEach((cell) => {
        const id = cell.getAttribute('data-tray-id') ?? '';
        const rect = cell.getBoundingClientRect();
        const local = new DOMRect(rect.left - base.right, rect.top - base.bottom, rect.width, rect.height);
        next.set(id, local);
        const before = trayRectsRef.current.get(id);
        if (!before || prefersReducedMotion() || typeof cell.animate !== 'function') return;
        const dx = before.left - local.left;
        const dy = before.top - local.top;
        if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) return;
        cell.animate(
          [{ translate: `${px(dx)} ${px(dy)}` }, { translate: '0px 0px' }],
          { duration: readCompactMotionMs('--nk-t-base', 360), easing: readCompactEasing() },
        );
      });
    }
    trayRectsRef.current = next;
  }, [candidates, ids, trayOpen]);

  // ── 让宿主重新收集上报的矩形：现在一次；平常的滑动播完一次；换排的一颗比一颗晚出发，最晚的那颗也落了位再一次 ──
  // （滑动途中量到的是半路的位置）。宿主比对过快照，没变就什么都不做
  const geometryKey = [
    phase, trayOpen, trayMounted, popoverOpen, activePopoverId ?? '', hintKey, order.join(), candidates.length,
    trayQuery.trim(),
    layout.direction, layout.cols, layout.box.left, layout.box.top, layout.box.width, layout.box.height,
  ].join('|');
  useEffect(() => {
    const notify = () => window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    const frame = window.requestAnimationFrame(notify);
    const settled = readCompactMotionMs('--nk-t-slow', 560) + 60;
    const timers = [settled, settled + COMPACT_TOOLBAR_MAX_ITEMS * REHANG_STEP_MS].map(delay => window.setTimeout(notify, delay));
    return () => {
      window.cancelAnimationFrame(frame);
      timers.forEach(timer => window.clearTimeout(timer));
    };
  }, [geometryKey]);

  const litIndex = heldId ? shownIds.indexOf(heldId) : -1;
  const editLabel = editing
    ? i18n('chat.toolbarEditDone', 'Done')
    : i18n('chat.toolbarEdit', 'Arrange');
  const stowedNote = stowedIds.length > 0 && !editing
    ? i18n('chat.toolbarStowedMore', '{{count}} more tucked in here', { count: String(stowedIds.length) })
    : '';
  const tagSlot = tagFor === TAIL ? layout.plus : layout.slots.find(slot => shownIds[slot.index] === tagFor) ?? null;
  const tagText = tagFor === TAIL ? editLabel : entries.get(tagFor as CompactToolbarItemId)?.label ?? '';
  // 它下面还挂着一颗的（两排时的上排），牌子贴在它自己的下沿上：不盖线、不压下面那颗，也不碰图标
  const tagRim = !!tagSlot && tagFor !== TAIL && tagSlot.row === 0
    && layout.slots.some(slot => slot.row === 1 && slot.col === tagSlot.col);
  useLayoutEffect(() => {
    const tag = tagRef.current;
    const root = rootRef.current;
    if (!tag || !root || !tagSlot) return;
    const bounds = getScreenBounds();
    const origin = root.getBoundingClientRect();
    const originX = origin.left;
    const radius = (tagFor === TAIL ? TOOLBAR_PLUS_SIZE : TOOLBAR_ORB_SIZE) / 2;
    tag.toggleAttribute('data-rim', tagRim);
    const floor = bounds.bottom - 4 - origin.top;
    let y = tagRim
      ? tagSlot.y + radius + TOOLBAR_LINK_LENGTH - 3 - tag.offsetHeight
      : tagSlot.y + radius + 7;
    if (!tagRim && y + tag.offsetHeight > floor) {
      // 贴着屏幕底边、下面放不下牌子：往上挪，压在它自己的下沿上
      tag.toggleAttribute('data-rim', true);
      y = floor - tag.offsetHeight;
    }
    const half = tag.offsetWidth / 2;
    const x = Math.max(bounds.left - originX + 4 + half, Math.min(bounds.right - originX - 4 - half, tagSlot.x));
    tag.style.left = px(x);
    tag.style.top = px(y);
  });

  const reportRef = useMemo(() => (key: string) => (node: HTMLDivElement | null) => {
    if (node) nodesRef.current.set(key, node);
    else nodesRef.current.delete(key);
  }, []);
  const hangerStyle = (slot: ToolbarSlot) => ({
    '--hang-i': getToolbarStagger(slot.col, layout.cols).toFixed(2),
    '--hang-dir': slot.col % 2 ? '-1' : '1',
    '--hang-arm': px(slot.row ? TOOLBAR_HANG_LENGTH + TOOLBAR_ORB_SIZE + TOOLBAR_LINK_LENGTH : TOOLBAR_HANG_LENGTH),
    '--hang-cord': px(slot.row ? TOOLBAR_LINK_LENGTH : TOOLBAR_HANG_LENGTH),
  } as CSSProperties);
  const hoverProps = (key: string, col: number) => ({
    onPointerEnter: () => {
      if (!open || dragRef.current?.active) return;
      if (!popoverOpen) setTagFor(key);
      if (!editing) nudge(col);
    },
    onPointerLeave: () => hideTag(key),
  });
  const focusProps = (key: string) => ({
    onFocus: (event: { currentTarget: HTMLElement }) => {
      if (open && !popoverOpen && event.currentTarget.matches(':focus-visible')) setTagFor(key);
    },
    onBlur: () => hideTag(key),
  });

  const hasPluginCandidates = useMemo(
    () => candidates.some(isCompactPluginItemId) || stowedIds.some(isCompactPluginItemId),
    [candidates, stowedIds],
  );
  const showTraySearch = hasPluginCandidates || candidates.length >= 10 || trayQuery.length > 0;
  const normalizedTrayQuery = trayQuery.trim().toLowerCase();
  const matchesTrayQuery = useCallback((id: CompactToolbarItemId) => {
    if (!normalizedTrayQuery) return true;
    const entry = entries.get(id);
    if (!entry) return false;
    const haystack = `${entry.label} ${entry.searchText ?? ''} ${id}`.toLowerCase();
    return haystack.includes(normalizedTrayQuery);
  }, [entries, normalizedTrayQuery]);
  const filteredStowedIds = useMemo(
    () => (normalizedTrayQuery ? stowedIds.filter(matchesTrayQuery) : stowedIds),
    [matchesTrayQuery, normalizedTrayQuery, stowedIds],
  );
  const filteredCandidates = useMemo(
    () => (normalizedTrayQuery ? candidates.filter(matchesTrayQuery) : candidates),
    [candidates, matchesTrayQuery, normalizedTrayQuery],
  );
  const builtinCandidates = useMemo(
    () => filteredCandidates.filter(id => !isCompactPluginItemId(id)),
    [filteredCandidates],
  );
  const pluginCandidates = useMemo(
    () => filteredCandidates.filter(isCompactPluginItemId),
    [filteredCandidates],
  );

  const renderTrayCell = (id: CompactToolbarItemId, stowed: boolean) => {
    const entry = entries.get(id);
    if (!entry) return null;
    const label = stowed
      ? i18n('chat.toolbarBringBackItem', 'Bring back {{name}}', { name: entry.label })
      : i18n('chat.toolbarAddItem', 'Put up {{name}}', { name: entry.label });
    return (
      <button
        key={id}
        className={`compact-tool-tray-cell${!stowed && order.length >= COMPACT_TOOLBAR_MAX_ITEMS ? ' is-full' : ''}`}
        type="button"
        aria-label={label}
        data-tray-id={id}
        data-nk-hover-row=""
        tabIndex={trayOpen ? 0 : -1}
        onMouseDown={event => event.preventDefault()}
        onClick={event => addItem(id, event.currentTarget, event.detail === 0)}
      >
        <span className="compact-tool-tray-orb">
          <span className="compact-tool-orb-face" aria-hidden="true" />
          <EntryArt entry={entry} className="compact-tool-orb-art" />
        </span>
        <span className="compact-tool-tray-label" data-nk-hover-line="">{entry.label}</span>
      </button>
    );
  };

  return (
    <div
      ref={rootRef}
      className="compact-tool-hang"
      data-hang-phase={phase}
      data-hang-editing={editing ? 'true' : undefined}
      data-hang-dragging={dragging ? 'true' : undefined}
      style={{
        '--hang-cols': getToolbarStagger(layout.cols, layout.cols).toFixed(2),
        '--hang-swing': getToolbarSwing(layout).toFixed(2),
      } as CSSProperties}
    >
      {visible ? <CompactToolHangerArt layout={layout} litIndex={litIndex} justLit={justLit} phase={phase} /> : null}
      {/* 上报用的框：框住圆钮、线、星和名字牌。桌面端的窗口按它长大，能点的只有里面带 hit-region 的那些。
          这一组不用 data-compact-geometry-item：壳给触屏画输入区域时会把带那个属性的元素整块算进去，空隙就点不穿了 */}
      <div
        id="compact-input-tool-drawer"
        ref={hangersRef}
        className="compact-input-tool-drawer compact-tool-hangers"
        role="group"
        aria-label={i18n('chat.toolDrawerAriaLabel', 'Tools')}
        aria-hidden={open ? undefined : 'true'}
        data-compact-input-tool-drawer-open={open ? 'true' : 'false'}
        data-compact-input-tool-drawer-direction={layout.direction}
        data-compact-geometry-owner={visible ? 'surface' : undefined}
        data-compact-geometry-group="toolHangers"
        data-compact-geometry-hit-scope="children"
        data-compact-no-drag="true"
        style={{
          left: px(layout.box.left),
          top: px(layout.box.top),
          width: px(layout.box.width),
          height: px(layout.box.height),
        }}
      >
        {visible ? (
          <div className="compact-tool-hangers-origin" style={{ left: px(-layout.box.left), top: px(-layout.box.top) }}>
            {layout.slots.map((slot) => {
              const id = shownIds[slot.index];
              const entry = entries.get(id);
              if (!entry) return null;
              const held = entry.isProp && heldId === id;
              const isPopoverAnchor = activePopoverId === id;
              const isActiveVisual = Boolean(entry.pressed) || isPopoverAnchor;
              const isDragging = dragging?.id === id;
              const toolClassName = entry.isProp
                ? 'compact-input-tool-item-avatar composer-emoji-btn'
                : entry.isPlugin
                  ? 'compact-input-tool-item-plugin'
                  : `compact-input-tool-item-${id}`;
              return (
                <div
                  key={id}
                  ref={reportRef(id)}
                  className={`compact-tool-hanger${held ? ' is-held-prop' : ''}${isDragging ? ' is-dragging' : ''}${isDragging && dragging?.out ? ' is-out' : ''}`}
                  data-row={slot.row}
                  data-col={slot.col}
                  style={hangerStyle(slot)}
                  onPointerDown={event => startDrag(id, event)}
                  {...hoverProps(id, slot.col)}
                >
                  <div className="compact-tool-hanger-swing">
                    <span className="compact-tool-hanger-cord" aria-hidden="true" />
                    <button
                      className={`composer-tool-btn compact-tool-orb compact-input-tool-cell compact-input-tool-item ${toolClassName}${
                        entry.extraClassName ? ` ${entry.extraClassName}` : ''}${
                        isActiveVisual ? ' is-active' : ''}${held && justLit ? ' is-just-lit' : ''}${
                        entry.busy ? ' is-busy' : ''}${entry.attention ? ' is-attention' : ''}`}
                      type="button"
                      aria-label={editing && canRemove
                        ? i18n('chat.toolbarRemoveItem', 'Take off {{name}}', { name: entry.label })
                        : entry.ariaLabel}
                      aria-pressed={editing || entry.hasPopup ? undefined : entry.pressed}
                      aria-haspopup={editing || !entry.hasPopup ? undefined : 'dialog'}
                      aria-expanded={editing || !entry.hasPopup ? undefined : isPopoverAnchor}
                      aria-busy={entry.busy || undefined}
                      disabled={(entry.disabled && !editing) || !open}
                      tabIndex={open ? 0 : -1}
                      data-compact-tool-id={id}
                      data-avatar-tool-id={entry.isProp ? id : undefined}
                      data-compact-tool-active={isActiveVisual ? 'true' : 'false'}
                      data-compact-hit-region={open ? 'true' : undefined}
                      data-compact-hit-region-id={`input:tool:${id}`}
                      data-compact-hit-region-kind="input-tool"
                      onMouseDown={event => event.preventDefault()}
                      onClick={event => handleOrbClick(entry, event)}
                      onContextMenu={editing ? undefined : entry.onContextMenu}
                      onKeyDown={event => handleOrbKeyDown(slot, id, event)}
                      {...focusProps(id)}
                    >
                      <span className="compact-tool-orb-face" aria-hidden="true" />
                      <EntryArt entry={entry} className="compact-tool-orb-art" mono={held} deep={isActiveVisual && !held} />
                    </button>
                    <svg className="compact-tool-orb-corner" viewBox="0 0 13 13" width="13" height="13" aria-hidden="true" focusable="false">
                      <path d={getStarPath(6.5, 6.5, 6.5)} />
                    </svg>
                    {entry.attention && !editing ? (
                      <span className="compact-tool-orb-attention" aria-hidden="true" />
                    ) : null}
                    {/* 只是鼠标停上来、焦点走到时的记号；整颗圆钮点一下都是拿掉 */}
                    {editing && canRemove ? (
                      <span
                        className="compact-tool-orb-minus"
                        aria-hidden="true"
                        data-compact-hit-region="true"
                        data-compact-hit-region-id={`input:tool-minus:${id}`}
                        data-compact-hit-region-kind="input-tool"
                        onPointerDown={event => event.stopPropagation()}
                        onClick={() => {
                          if (Date.now() - lastRemovalRef.current >= REMOVE_DEDUPE_MS) removeItem(id, false);
                        }}
                      >
                        <NekoIcon name="minus" />
                      </span>
                    ) : null}
                    {editing && entry.onConfigureMode ? (
                      <button
                        type="button"
                        className="compact-tool-orb-gear"
                        aria-label={i18n('chat.toolbarPluginConfigureMode', 'Configure {{name}} click action', { name: entry.label })}
                        tabIndex={open ? 0 : -1}
                        data-compact-hit-region="true"
                        data-compact-hit-region-id={`input:tool-mode:${id}`}
                        data-compact-hit-region-kind="input-tool"
                        onMouseDown={event => event.preventDefault()}
                        onPointerDown={event => event.stopPropagation()}
                        onClick={(event) => {
                          event.stopPropagation();
                          entry.onConfigureMode?.(event.detail === 0);
                        }}
                      >
                        <NekoIcon name="gear" />
                      </button>
                    ) : null}
                  </div>
                </div>
              );
            })}
            <div
              ref={reportRef(TAIL)}
              className="compact-tool-hanger compact-tool-hanger-tail"
              data-col={layout.plus.col}
              style={hangerStyle(layout.plus)}
              {...hoverProps(TAIL, layout.plus.col)}
            >
              <div className="compact-tool-hanger-swing">
                <span className="compact-tool-hanger-cord" aria-hidden="true" />
                <button
                  className="composer-tool-btn compact-tool-orb compact-tool-arrange"
                  type="button"
                  aria-label={stowedNote ? `${editLabel}, ${stowedNote}` : editLabel}
                  aria-expanded={editing}
                  disabled={!open || !editable}
                  tabIndex={open ? 0 : -1}
                  data-compact-hit-region={open ? 'true' : undefined}
                  data-compact-hit-region-id="input:tool-arrange"
                  data-compact-hit-region-kind="input-tool"
                  onMouseDown={event => event.preventDefault()}
                  onClick={() => onEditingChange(!editing)}
                  {...focusProps(TAIL)}
                >
                  <span className="compact-tool-orb-face" aria-hidden="true" />
                  <NekoIcon name="plus" className="compact-tool-orb-art compact-tool-arrange-plus" />
                  <NekoIcon name="check" className="compact-tool-orb-art compact-tool-arrange-check" />
                </button>
                <span className={`compact-tool-stowed-count nk-num${stowedNote ? ' is-on' : ''}`} aria-hidden="true">
                  {stowedIds.length > 0 ? `+${stowedIds.length}` : ''}
                </span>
              </div>
            </div>
          </div>
        ) : null}
      </div>
      <div ref={ghostLayerRef} className="compact-tool-ghosts" aria-hidden="true" />
      {visible && !popoverOpen && tagSlot ? (
        <div ref={tagRef} className="compact-tool-tag" aria-hidden="true">{tagText}</div>
      ) : null}
      <CompactToolPopover
        open={popoverOpen}
        spec={popoverOpen ? popover : null}
        anchorSlot={activePopoverId ? layout.slots.find(slot => shownIds[slot.index] === activePopoverId) ?? null : null}
        layout={layout}
        glassTop={open ? glassTop : lastOpenRef.current.glassTop}
        rootRef={rootRef}
        anchorElement={activePopoverId ? nodesRef.current.get(activePopoverId)?.querySelector('button') ?? null : null}
        onClose={reason => onPopoverClose?.(reason)}
        onReserveChange={onPopoverReserveChange}
      />
      {trayMounted || hint ? (
        <div
          ref={floatRef}
          className="compact-tool-float"
          data-compact-geometry-owner="surface"
          data-compact-geometry-group="toolTray"
          data-compact-geometry-hit-scope="children"
          data-compact-no-drag="true"
          style={{
            '--hang-float-right': px(-layout.width),
            '--hang-float-above': px(-floatEdge + 14),
            '--hang-float-below': px(Math.max(layout.box.top + layout.box.height, 0) + 4),
          } as CSSProperties}
        >
          {hint ? (
            <div key={hint.key} className={`nk-toast compact-tool-hint${hint.warn ? ' nk-toast--warn' : ''}`} role="status">
              <span className="nk-toast__dot"><NekoIcon name={hint.warn ? 'info' : 'check'} className="nk-icon--sm" /></span>
              <span ref={fitHintText} className="compact-tool-hint-text">{hint.text}</span>
            </div>
          ) : null}
          {trayMounted ? (
            <div
              ref={trayRef}
              className={`compact-tool-tray nk-glass--sky${trayOpen ? '' : ' is-leaving'}`}
              role="group"
              aria-label={i18n('chat.toolbarTrayTitle', 'More to put up')}
              aria-hidden={trayOpen ? undefined : 'true'}
              data-compact-hit-region={trayOpen ? 'true' : undefined}
              data-compact-hit-region-id="input:tool-tray"
              data-compact-hit-region-kind="input-tool"
            >
              <div className="compact-tool-tray-head">
                <span className="compact-tool-tray-title">
                  {candidates.length > 0
                    ? i18n('chat.toolbarTrayTitle', 'More to put up')
                    : i18n('chat.toolbarTrayEmpty', 'Everything is up')}
                </span>
                <button
                  className="compact-tool-tray-manage nk-btn nk-btn--tonal nk-btn--sm"
                  type="button"
                  tabIndex={trayOpen ? 0 : -1}
                  onMouseDown={event => event.preventDefault()}
                  onClick={(event) => {
                    if (trayOpen) onManageProps(event.currentTarget.getBoundingClientRect());
                  }}
                >
                  {i18n('chat.toolbarManageProps', 'Manage, make props')}
                </button>
              </div>
              {showTraySearch ? (
                <div className="nk-field compact-tool-tray-search">
                  <NekoIcon name="search" className="compact-tool-tray-search-icon" />
                  <input
                    type="text"
                    value={trayQuery}
                    tabIndex={trayOpen ? 0 : -1}
                    placeholder={i18n('chat.toolbarTraySearchPlaceholder', 'Search tools or plugins')}
                    aria-label={i18n('chat.toolbarTraySearchPlaceholder', 'Search tools or plugins')}
                    onChange={event => setTrayQuery(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter') {
                        // 搜索框位于外层 <form className="composer"> 内，阻止 Enter 触发聊天草稿隐式提交
                        event.preventDefault();
                        return;
                      }
                      if (event.key === 'Escape' && trayQuery) {
                        event.stopPropagation();
                        setTrayQuery('');
                      }
                    }}
                  />
                  {trayQuery ? (
                    <button
                      type="button"
                      className="compact-tool-tray-search-clear"
                      tabIndex={trayOpen ? 0 : -1}
                      aria-label={i18n('chat.toolbarTraySearchClear', 'Clear search')}
                      onMouseDown={event => event.preventDefault()}
                      onClick={() => setTrayQuery('')}
                    >
                      <NekoIcon name="x" />
                    </button>
                  ) : null}
                </div>
              ) : null}
              <div className="compact-tool-tray-scroll">
                {filteredStowedIds.length > 0 ? (
                  <>
                    <div className="compact-tool-tray-note">{i18n('chat.toolbarTrayStowed', 'The bar is too narrow for these, so they wait here')}</div>
                    <div className="compact-tool-tray-grid">{filteredStowedIds.map(id => renderTrayCell(id, true))}</div>
                  </>
                ) : null}
                {builtinCandidates.length > 0 ? (
                  <div className="compact-tool-tray-grid">{builtinCandidates.map(id => renderTrayCell(id, false))}</div>
                ) : null}
                {pluginCandidates.length > 0 ? (
                  <>
                    {builtinCandidates.length > 0 ? (
                      <div className="compact-tool-tray-note compact-tool-tray-section-note">
                        {i18n('chat.toolbarTrayPluginsSection', 'Plugins')}
                      </div>
                    ) : null}
                    <div className="compact-tool-tray-grid">{pluginCandidates.map(id => renderTrayCell(id, false))}</div>
                  </>
                ) : null}
                {normalizedTrayQuery && filteredStowedIds.length === 0 && filteredCandidates.length === 0 ? (
                  <div className="compact-tool-tray-note compact-tool-tray-no-match">
                    {i18n('chat.toolbarTrayNoMatch', 'No matching tools or plugins')}
                  </div>
                ) : null}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
