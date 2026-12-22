// 从聊天条某颗圆钮弹出来的通用小面板：一起玩、一起看（以及后续表情包等）共用这一套外壳。
//
// 位置：优先摆在挂件串的外侧，不压圆钮、不压聊天条；外侧放不下换到聊天条另一侧；
// 左右不出屏幕（桌面端是工作区），首页上躲开她身边那一列圆钮。
// 桌面端透明窗：外层按 toolTray 同款声明 data-compact-geometry-owner="surface" + hit-scope="children"，
// 面板本体挂 data-compact-hit-region="true"，退场期间不截获点击。
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type RefObject,
} from 'react';
import { prefersReducedMotion, readCompactMotionMs } from '../compactMotion';
import type { CompactToolbarLayout, ToolbarSlot } from './compactToolbarGeometry';
import type { CompactToolbarItemId } from './compactToolbarItems';
import { i18n } from '../../i18n';
import type { MiniGameLaunchType, WatchTogetherLaunchRequest } from '../../message-schema';
import { NekoIcon, type NekoIconName } from '../../ui/NekoIcon';

export type CompactToolPopoverCloseReason = 'escape' | 'outside' | 'blur' | 'toggle' | 'action';

export type CompactToolPopoverReserve = {
  above: number;
  below: number;
};

export type CompactToolPopoverSpec = {
  id: CompactToolbarItemId;
  title: string;
  ariaLabel: string;
  className?: string;
  titleAction?: ReactNode;
  autoFocus?: 'none' | 'first' | 'input';
  /** Changes trigger desktop hit-region refresh without remounting or replaying enter animation. */
  layoutVersion?: string;
  /** Ref whose `.current === true` suppresses window-blur dismissal (e.g. while a native file chooser is open). */
  suppressBlurCloseRef?: RefObject<boolean>;
  content: ReactNode;
};

type DesktopLayout = {
  workArea?: { x?: number; y?: number; width?: number; height?: number } | null;
  windowBounds?: { x?: number; y?: number } | null;
} | null;

const SIDE_BUTTONS_SELECTOR = '[id$="-floating-buttons"] [id*="-btn-"], [id$="-lock-icon"]';
const POPOVER_GAP = 12;
const VIEWPORT_PADDING = 8;
const px = (value: number) => `${Math.round(value * 10) / 10}px`;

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

export type ParsedWatchTogetherInput =
  | { kind: 'empty' }
  | { kind: 'url'; url: string }
  | { kind: 'topic'; topic: string };

const BVID_RE = /^BV[0-9A-Za-z]{10}$/;
const BILIBILI_URL_RE = /^(?:https?:\/\/)?(?:www\.|m\.)?(?:bilibili\.com\/|b23\.tv\/)\S+$/i;

// 把用户输进「一起看」小面板的内容分两路：B 站链接 / BV 号走指定准备，其余一律当作主题词让她挑
export function parseWatchTogetherInput(raw: string): ParsedWatchTogetherInput {
  const trimmed = raw.trim();
  if (!trimmed) return { kind: 'empty' };
  if (BVID_RE.test(trimmed)) return { kind: 'url', url: trimmed };
  if (BILIBILI_URL_RE.test(trimmed)) {
    const url = /^https?:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
    return { kind: 'url', url };
  }
  return { kind: 'topic', topic: trimmed };
}

type CompactToolPopoverProps = {
  open: boolean;
  spec: CompactToolPopoverSpec | null;
  anchorSlot: ToolbarSlot | null;
  layout: CompactToolbarLayout;
  glassTop: number;
  rootRef: RefObject<HTMLDivElement | null>;
  anchorElement: HTMLElement | null;
  onClose: (reason: CompactToolPopoverCloseReason) => void;
  onReserveChange?: (reserve: CompactToolPopoverReserve) => void;
};

export function CompactToolPopover({
  open,
  spec,
  anchorSlot,
  layout,
  glassTop,
  rootRef,
  anchorElement,
  onClose,
  onReserveChange,
}: CompactToolPopoverProps) {
  const isOpen = open && spec !== null;
  const currentOpenId = isOpen && spec ? spec.id : null;
  const [rendered, setRendered] = useState<CompactToolPopoverSpec | null>(spec);
  const [contentKey, setContentKey] = useState(0);
  const [prevOpenState, setPrevOpenState] = useState<{ open: boolean; id: CompactToolbarItemId | null }>({
    open: isOpen,
    id: currentOpenId,
  });
  const [cachedAnchorSlot, setCachedAnchorSlot] = useState<ToolbarSlot | null>(anchorSlot);
  if (isOpen && spec && rendered !== spec) {
    setRendered(spec);
  }
  if (isOpen && anchorSlot && cachedAnchorSlot !== anchorSlot) {
    setCachedAnchorSlot(anchorSlot);
  }
  if (prevOpenState.open !== isOpen || prevOpenState.id !== currentOpenId) {
    setPrevOpenState({ open: isOpen, id: currentOpenId });
    if (isOpen && (!prevOpenState.open || prevOpenState.id !== currentOpenId)) {
      setContentKey(value => value + 1);
    }
  }
  const mounted = isOpen || rendered !== null;
  const leaving = !isOpen && rendered !== null;
  const effectiveAnchorSlot = isOpen ? anchorSlot : cachedAnchorSlot;

  const wrapRef = useRef<HTMLDivElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const onReserveChangeRef = useRef(onReserveChange);
  onReserveChangeRef.current = onReserveChange;
  const lastReserveRef = useRef<CompactToolPopoverReserve>({ above: 0, below: 0 });
  const emitReserve = (next: CompactToolPopoverReserve) => {
    if (lastReserveRef.current.above === next.above && lastReserveRef.current.below === next.below) return;
    lastReserveRef.current = next;
    onReserveChangeRef.current?.(next);
  };
  const anchorElementRef = useRef(anchorElement);
  anchorElementRef.current = anchorElement;
  const lastAnchorElementRef = useRef<HTMLElement | null>(anchorElement);
  if (isOpen && anchorElement) {
    lastAnchorElementRef.current = anchorElement;
  }
  const suppressFocusRestoreRef = useRef(false);
  const suppressBlurCloseSpecRef = useRef<RefObject<boolean> | undefined>(undefined);
  suppressBlurCloseSpecRef.current = isOpen ? spec?.suppressBlurCloseRef : undefined;

  // 退场过渡播完后卸载 DOM；开启减少动效时立刻卸掉
  useEffect(() => {
    if (isOpen || !rendered) return undefined;
    const delay = prefersReducedMotion() ? 0 : readCompactMotionMs('--nk-t-fast', 180);
    const timer = window.setTimeout(() => setRendered(null), delay);
    return () => window.clearTimeout(timer);
  }, [isOpen, rendered]);

  // 打开时按策略放焦点：输入类面板直接聚焦输入框；按钮网格仅键盘打开时聚焦第一项，鼠标点开不画多余焦点框
  const openedId = currentOpenId;
  const autoFocusMode = isOpen && spec ? (spec.autoFocus ?? 'first') : 'none';
  const previousOpenedIdRef = useRef<CompactToolbarItemId | null>(null);
  useEffect(() => {
    const previous = previousOpenedIdRef.current;
    previousOpenedIdRef.current = openedId;
    if (openedId && openedId !== previous) {
      suppressFocusRestoreRef.current = false;
      if (autoFocusMode === 'input') {
        const input = panelRef.current?.querySelector<HTMLElement>('input:not(:disabled), textarea:not(:disabled)');
        input?.focus({ preventScroll: true });
      } else if (autoFocusMode === 'first') {
        const first = panelRef.current?.querySelector<HTMLElement>(
          '.compact-tool-pop-body button:not(:disabled), .compact-tool-pop-body input:not(:disabled), button:not(:disabled)',
        );
        first?.focus({ preventScroll: true });
      }
      return;
    }
    // 面板通过键盘（如 Esc）关闭且焦点仍在面板内时，把焦点还给最后一个有效锚点；外部点击或失焦不抢焦
    if (!openedId && previous) {
      const shouldRestore = !suppressFocusRestoreRef.current
        && Boolean(panelRef.current?.contains(document.activeElement));
      suppressFocusRestoreRef.current = false;
      if (shouldRestore) {
        const anchor = anchorElementRef.current ?? lastAnchorElementRef.current;
        if (anchor && anchor.isConnected) {
          anchor.focus({ preventScroll: true });
        }
      }
    }
  }, [autoFocusMode, openedId]);

  // 点面板和触发圆钮以外关闭；桌面端点击透明聊天窗外面时靠 window blur 关闭
  useEffect(() => {
    if (!isOpen) return undefined;
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (panelRef.current?.contains(target)) return;
      if (anchorElementRef.current?.contains(target)) return;
      suppressFocusRestoreRef.current = true;
      onCloseRef.current('outside');
    };
    const handleWindowBlur = () => {
      if (suppressBlurCloseSpecRef.current?.current) return;
      suppressFocusRestoreRef.current = true;
      onCloseRef.current('blur');
    };
    document.addEventListener('pointerdown', handlePointerDown, true);
    window.addEventListener('blur', handleWindowBlur);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true);
      window.removeEventListener('blur', handleWindowBlur);
    };
  }, [isOpen]);

  // 定位：外侧优先、放不下翻另一侧；水平以触发圆钮为中心，避开屏幕边和首页左侧圆钮列；
  // 同时向 App 汇报浮层向上/向下外扩的高度，让气泡记录与音乐条顺滑上移避让。
  const positionAndMeasureRef = useRef<() => void>(() => {});
  positionAndMeasureRef.current = () => {
    const wrap = wrapRef.current;
    const panel = panelRef.current;
    const root = rootRef.current;
    if (!wrap || !panel || !root || !mounted) {
      emitReserve({ above: 0, below: 0 });
      return;
    }
    const bounds = getScreenBounds();
    const origin = root.getBoundingClientRect();
    const maxWidth = Math.max(164, bounds.right - bounds.left - VIEWPORT_PADDING * 2);
    wrap.style.setProperty('--hang-pop-max-w', px(maxWidth));

    const topEdgeAbs = origin.top + (layout.direction === 'up' ? layout.highest : glassTop);
    const bottomEdgeAbs = origin.top + (layout.direction === 'down' ? Math.max(layout.box.top + layout.box.height, 0) : 0);
    const roomBelow = bounds.bottom - VIEWPORT_PADDING - (bottomEdgeAbs + POPOVER_GAP);
    const roomAbove = topEdgeAbs - POPOVER_GAP - (bounds.top + VIEWPORT_PADDING);

    // 先以两侧最大可用高度解除旧上限再测量自然高度，再写入最终方向上限并重读高度，避免沿用旧上限导致定位偏移
    const probeMaxHeight = Math.max(150, Math.floor(Math.max(roomBelow, roomAbove)));
    wrap.style.setProperty('--hang-pop-max-h', px(probeMaxHeight));

    const panelWidth = Math.min(panel.offsetWidth || 300, maxWidth);
    const naturalHeight = panel.offsetHeight || 120;

    const preferBelow = layout.direction === 'down';
    const side: 'above' | 'below' = preferBelow
      ? (roomBelow >= naturalHeight || roomBelow >= roomAbove ? 'below' : 'above')
      : (roomAbove >= naturalHeight || roomAbove >= roomBelow ? 'above' : 'below');

    const availableRoom = Math.max(150, Math.floor(side === 'below' ? roomBelow : roomAbove));
    wrap.style.setProperty('--hang-pop-max-h', px(availableRoom));
    const finalHeight = panel.offsetHeight || naturalHeight;
    const effectiveHeight = Math.min(finalHeight, availableRoom);

    let absTop = side === 'below'
      ? bottomEdgeAbs + POPOVER_GAP
      : topEdgeAbs - POPOVER_GAP - effectiveHeight;
    absTop = Math.max(bounds.top + 6, Math.min(bounds.bottom - 6 - effectiveHeight, absTop));

    const anchorCenterAbs = origin.left + (effectiveAnchorSlot ? effectiveAnchorSlot.x : layout.width / 2);
    let absLeft = anchorCenterAbs - panelWidth / 2;
    if (panelWidth <= layout.width) {
      absLeft = Math.max(origin.left, Math.min(origin.left + layout.width - panelWidth, absLeft));
    }

    // 首页上她身边那列圆钮：纵向和面板有交叠时，横向把安全边界往里缩
    let safeLeft = bounds.left + VIEWPORT_PADDING;
    let safeRight = bounds.right - VIEWPORT_PADDING;
    const obstacles = Array.from(document.querySelectorAll<HTMLElement>(SIDE_BUTTONS_SELECTOR))
      .map(el => el.getBoundingClientRect())
      .filter(rect => rect.width > 0 && rect.height > 0 && rect.bottom > absTop - 4 && rect.top < absTop + effectiveHeight + 4);
    const barCenter = origin.left + layout.width / 2;
    obstacles.forEach((obs) => {
      const obsCenter = obs.left + obs.width / 2;
      if (obsCenter <= barCenter) {
        safeLeft = Math.max(safeLeft, obs.right + 8);
      } else {
        safeRight = Math.min(safeRight, obs.left - 8);
      }
    });

    if (safeRight - safeLeft >= panelWidth) {
      absLeft = Math.max(safeLeft, Math.min(safeRight - panelWidth, absLeft));
    } else {
      absLeft = Math.max(bounds.left + VIEWPORT_PADDING, Math.min(bounds.right - VIEWPORT_PADDING - panelWidth, absLeft));
    }

    const originX = Math.max(20, Math.min(Math.max(20, panelWidth - 20), anchorCenterAbs - absLeft));
    wrap.setAttribute('data-side', side);
    wrap.style.setProperty('--hang-pop-origin-x', px(originX));
    wrap.style.left = px(absLeft - origin.left);
    wrap.style.top = px(absTop - origin.top);

    if (!isOpen) {
      emitReserve({ above: 0, below: 0 });
      return;
    }
    if (side === 'above') {
      const aboveExtent = Math.max(0, Math.ceil((origin.top + glassTop) - absTop) + 10);
      emitReserve({ above: aboveExtent, below: 0 });
    } else {
      // 历史区的 --compact-stack-glass-extra 已含附件高度，向下展开时从玻璃底边计量，避免重复扣减
      const glassDown = layout.direction === 'down' ? layout.glassEdge : 0;
      const belowExtent = Math.max(0, Math.ceil((absTop + effectiveHeight) - (origin.top + glassDown)) + 8);
      emitReserve({ above: 0, below: belowExtent });
    }
  };

  useLayoutEffect(() => {
    positionAndMeasureRef.current();
  });

  // 面板内部高度变化（图片加载、原地切视图、展开内联编辑）时重新贴位并同步避让高度
  useEffect(() => {
    if (!isOpen) {
      emitReserve({ above: 0, below: 0 });
      return undefined;
    }
    const panel = panelRef.current;
    if (!panel || typeof ResizeObserver === 'undefined') return undefined;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      if (frame) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        positionAndMeasureRef.current();
      });
    });
    observer.observe(panel);
    return () => {
      if (frame) window.cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [isOpen, openedId]);

  useEffect(() => () => {
    emitReserve({ above: 0, below: 0 });
  }, []);

  // 出现、切换、关闭、退场结束后（以及同面板原地切换视图时）都通知宿主重算桌面可点区域
  const layoutVersion = isOpen && spec ? (spec.layoutVersion ?? '') : '';
  useEffect(() => {
    const notify = () => window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    const frame = window.requestAnimationFrame(notify);
    const delay = prefersReducedMotion() ? 0 : readCompactMotionMs('--nk-t-base', 360) + 40;
    const timer = window.setTimeout(notify, delay);
    return () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(timer);
    };
  }, [isOpen, mounted, openedId, layoutVersion, layout.direction, layout.width, layout.box.top, layout.box.height]);

  if (!mounted || !rendered) return null;

  return (
    <div
      ref={wrapRef}
      className="compact-tool-pop-wrap"
      data-compact-geometry-owner="surface"
      data-compact-geometry-group="toolPopover"
      data-compact-geometry-hit-scope="children"
      data-compact-no-drag="true"
    >
      <div
        ref={panelRef}
        className={`compact-tool-pop nk-glass--sky${rendered.className ? ` ${rendered.className}` : ''}${leaving ? ' is-leaving' : ''}`}
        role="dialog"
        aria-label={rendered.ariaLabel}
        aria-hidden={leaving ? 'true' : undefined}
        data-compact-popover-id={rendered.id}
        data-compact-hit-region={leaving ? undefined : 'true'}
        data-compact-hit-region-id="input:tool-popover"
        data-compact-hit-region-kind="input-tool"
      >
        <div className="compact-tool-pop-head">
          <span className="compact-tool-pop-title">{rendered.title}</span>
          {rendered.titleAction}
        </div>
        <div key={contentKey} className="compact-tool-pop-body">
          {rendered.content}
        </div>
      </div>
    </div>
  );
}

// ── 「一起玩」小面板内容：四个内置小游戏（不含小剧场） ─────────────────────
type PlayGameItem = {
  id: MiniGameLaunchType;
  icon: NekoIconName;
  labelKey: string;
  fallback: string;
};

const PLAY_GAMES: ReadonlyArray<PlayGameItem> = [
  { id: 'soccer', icon: 'soccer', labelKey: 'chat.playGameSoccer', fallback: 'Soccer' },
  { id: 'badminton', icon: 'shuttle', labelKey: 'chat.playGameBadminton', fallback: 'Badminton' },
  { id: 'air_basketball', icon: 'hoop', labelKey: 'chat.playGameBasketball', fallback: 'Air hoops' },
  { id: 'drawing_guess', icon: 'palette', labelKey: 'chat.playGameDrawingGuess', fallback: 'Draw & guess' },
];

export function PlayTogetherPopoverContent({
  onSelect,
}: {
  onSelect: (game: MiniGameLaunchType) => void;
}) {
  const buttonsRef = useRef<Array<HTMLButtonElement | null>>([]);
  const handleKeyDown = (index: number, event: ReactKeyboardEvent<HTMLButtonElement>) => {
    const count = PLAY_GAMES.length;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      event.preventDefault();
      buttonsRef.current[(index + 1) % count]?.focus();
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      event.preventDefault();
      buttonsRef.current[(index - 1 + count) % count]?.focus();
    } else if (event.key === 'Home') {
      event.preventDefault();
      buttonsRef.current[0]?.focus();
    } else if (event.key === 'End') {
      event.preventDefault();
      buttonsRef.current[count - 1]?.focus();
    }
  };
  return (
    <div className="compact-tool-pop-cells" role="group" aria-label={i18n('chat.toolDrawerPlay', 'Play together')}>
      {PLAY_GAMES.map((game, index) => {
        const label = i18n(game.labelKey, game.fallback);
        return (
          <button
            key={game.id}
            ref={(node) => { buttonsRef.current[index] = node; }}
            className="compact-tool-pop-cell"
            type="button"
            data-play-game-id={game.id}
            onMouseDown={event => event.preventDefault()}
            onClick={() => onSelect(game.id)}
            onKeyDown={event => handleKeyDown(index, event)}
          >
            <NekoIcon name={game.icon} entry className="compact-tool-pop-cell-icon" />
            <span className="compact-tool-pop-cell-label">{label}</span>
          </button>
        );
      })}
    </div>
  );
}

// ── 「一起看」小面板内容：支持贴 B 站链接 / BV 号，或直接输入主题词，或让她挑 ──
export function WatchTogetherPopoverContent({
  onLaunch,
}: {
  onLaunch: (request: WatchTogetherLaunchRequest) => void;
}) {
  const [value, setValue] = useState('');
  const parsed = parseWatchTogetherInput(value);
  const canStart = parsed.kind !== 'empty';

  const handleStart = () => {
    if (parsed.kind === 'url') {
      onLaunch({ mode: 'prepare', url: parsed.url });
    } else if (parsed.kind === 'topic') {
      onLaunch({ mode: 'discover', topic: parsed.topic });
    }
  };

  const handleInputKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.key !== 'Enter' || event.nativeEvent.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    if (canStart) handleStart();
  };

  const handleLetHerPick = () => {
    if (parsed.kind === 'topic') {
      onLaunch({ mode: 'discover', topic: parsed.topic });
    } else if (parsed.kind === 'url') {
      onLaunch({ mode: 'prepare', url: parsed.url });
    } else {
      onLaunch({ mode: 'discover' });
    }
  };

  return (
    <div className="compact-tool-pop-watch-form">
      <label className="nk-field compact-tool-pop-field" data-compact-no-drag="true">
        <NekoIcon name="link" className="compact-tool-pop-field-icon" />
        <input
          type="text"
          value={value}
          maxLength={300}
          spellCheck={false}
          data-compact-no-drag="true"
          placeholder={i18n('chat.watchPopoverPlaceholder', 'Paste a Bilibili link or type a topic')}
          aria-label={i18n('chat.watchPopoverPlaceholder', 'Paste a Bilibili link or type a topic')}
          onChange={event => setValue(event.target.value)}
          onKeyDown={handleInputKeyDown}
        />
      </label>
      <div className="compact-tool-pop-actions">
        <button
          className="nk-btn nk-btn--secondary nk-btn--sm"
          type="button"
          data-watch-action="discover"
          onClick={handleLetHerPick}
        >
          <NekoIcon name="star" className="nk-icon--sm" />
          <span>{i18n('chat.watchPopoverPick', 'Let her pick')}</span>
        </button>
        <button
          className="nk-btn nk-btn--primary nk-btn--sm"
          type="button"
          data-watch-action="start"
          disabled={!canStart}
          onClick={handleStart}
        >
          <span>{i18n('chat.watchPopoverStart', 'Start')}</span>
        </button>
      </div>
    </div>
  );
}
