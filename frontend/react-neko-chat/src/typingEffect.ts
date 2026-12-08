import { useEffect } from 'react';
import type { RefObject } from 'react';

// 聊天栏「打字特效」。
//
// 开关和样式是本机外观偏好，由设置窗口「外观」分区（static/avatar/avatar-ui-menu.js typingEffectRow）写入
// localStorage，键名、事件名、样式名须与那边保持一致。React 不持有这份状态，也不因它重渲染：
// 每次输入时读闭包里的最新值；跨窗口（桌面端独立的聊天窗）靠 storage 事件，同页靠自定义事件。
//
// 动效按设计语言（docs/design/ui-overhaul/00-design-language.md「三、动效」）分日夜：
// 晴窗是「漫」（铺过去、慢慢淡），星辉是「点」（一下点亮、余辉慢慢收）。两边的差别全在 styles.css 里按
// [data-theme="dark"] 分开写；颜色只用样式库的变量（--nk-lit 等），换配色时自动跟着换。
export const TYPING_EFFECT_STORAGE_KEY = 'neko.chatTypingEffect.enabled';
export const TYPING_EFFECT_STYLE_STORAGE_KEY = 'neko.chatTypingEffect.style';
export const TYPING_EFFECT_CHANGED_EVENT = 'neko-chat-typing-effect-changed';

// 可选的样式。加一种：在这里登记、写它的 render，并在设置窗口的样式名单里加上同名的一项。
export const TYPING_EFFECT_STYLES = ['glow-line'] as const;
export type TypingEffectStyle = typeof TYPING_EFFECT_STYLES[number];
export const DEFAULT_TYPING_EFFECT_STYLE: TypingEffectStyle = 'glow-line';

export const TYPING_EFFECT_LAYER_CLASS = 'neko-typing-effect-layer';
export const TYPING_EFFECT_ITEM_CLASS = 'neko-typing-fx';

// 同一时刻最多存活的特效元素数：连按或长粘贴时不再继续叠加。
export const TYPING_EFFECT_MAX_ITEMS = 40;
// 动画结束后移除；动画被禁用（不触发 animationend）时用这个兜底。
const ITEM_FALLBACK_REMOVE_MS = 1600;

const INPUT_SELECTOR = 'textarea.composer-input';
// 打完一个词：空白或常见的中英文标点。输入法上屏也算一个词。
const WORD_END_PATTERN = /[\s,.!?;:~，。！？、；：～…）)」』】]$/u;

function readStorage(key: string): string | null {
  try {
    return window.localStorage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

export function readTypingEffectEnabled(): boolean {
  // 默认关闭：只有显式存过 'true' 才开启。
  return readStorage(TYPING_EFFECT_STORAGE_KEY) === 'true';
}

export function readTypingEffectStyle(): TypingEffectStyle {
  const stored = readStorage(TYPING_EFFECT_STYLE_STORAGE_KEY);
  return (TYPING_EFFECT_STYLES as readonly string[]).includes(stored ?? '')
    ? stored as TypingEffectStyle
    : DEFAULT_TYPING_EFFECT_STYLE;
}

// 镜像 div 需要复制的排版属性，保证换行位置与 textarea 一致。
const MIRROR_PROPERTIES = [
  'boxSizing', 'width', 'height', 'overflowX', 'overflowY',
  'borderTopWidth', 'borderRightWidth', 'borderBottomWidth', 'borderLeftWidth', 'borderStyle',
  'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft',
  'fontStyle', 'fontVariant', 'fontWeight', 'fontStretch', 'fontSize', 'lineHeight', 'fontFamily',
  'textAlign', 'textTransform', 'textIndent', 'letterSpacing', 'wordSpacing', 'tabSize',
  'wordBreak', 'overflowWrap',
] as const;

export interface CaretBox {
  /** 光标的横坐标（视口坐标）。 */
  x: number;
  /** 光标所在行的上沿。 */
  top: number;
  /** 行高。 */
  lineHeight: number;
}

/** 文本里第 position 个字符前的光标位置（视口坐标）。输入框不可见时返回 null。 */
export function getCaretBox(textarea: HTMLTextAreaElement, position: number): CaretBox | null {
  const doc = textarea.ownerDocument;
  const view = doc.defaultView;
  if (!doc.body || !view) return null;
  const rect = textarea.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return null;

  const computed = view.getComputedStyle(textarea);
  const mirror = doc.createElement('div');
  const mirrorStyle = mirror.style as unknown as Record<string, string>;
  const sourceStyle = computed as unknown as Record<string, string>;
  MIRROR_PROPERTIES.forEach((property) => {
    mirrorStyle[property] = sourceStyle[property];
  });
  Object.assign(mirror.style, {
    position: 'absolute',
    visibility: 'hidden',
    top: '0',
    left: '-9999px',
    whiteSpace: 'pre-wrap',
    overflow: 'hidden',
  });

  mirror.textContent = textarea.value.slice(0, position);
  const marker = doc.createElement('span');
  // 标记后面跟上剩余文本，换行位置才和真实输入框一致。
  marker.textContent = textarea.value.slice(position) || '.';
  mirror.appendChild(marker);
  doc.body.appendChild(mirror);
  const markerLeft = marker.offsetLeft;
  const markerTop = marker.offsetTop;
  mirror.remove();

  const fontSize = parseFloat(computed.fontSize) || 14;
  const lineHeight = parseFloat(computed.lineHeight) || fontSize * 1.34;
  return {
    x: Math.min(Math.max(rect.left + markerLeft - textarea.scrollLeft, rect.left), rect.right),
    top: rect.top + markerTop - textarea.scrollTop,
    lineHeight,
  };
}

function ensureLayer(doc: Document): HTMLElement | null {
  if (!doc.body) return null;
  const existing = doc.body.querySelector<HTMLElement>(`:scope > .${TYPING_EFFECT_LAYER_CLASS}`);
  if (existing) return existing;
  const layer = doc.createElement('div');
  layer.className = TYPING_EFFECT_LAYER_CLASS;
  layer.setAttribute('aria-hidden', 'true');
  doc.body.appendChild(layer);
  return layer;
}

function removeItem(item: HTMLElement): void {
  const layer = item.parentElement;
  item.remove();
  // 最后一个消失后把图层也撤掉，不常驻 DOM。
  if (layer && layer.childElementCount === 0) layer.remove();
}

/** 往特效层里放一个元素，位置和其余参数写成 CSS 变量。层满了返回 false。 */
function placeItem(doc: Document, variant: string, x: number, y: number, vars: Record<string, string> = {}): boolean {
  const layer = ensureLayer(doc);
  if (!layer) return false;
  if (layer.childElementCount >= TYPING_EFFECT_MAX_ITEMS) return false;
  const item = doc.createElement('span');
  item.className = `${TYPING_EFFECT_ITEM_CLASS} ${TYPING_EFFECT_ITEM_CLASS}--${variant}`;
  item.style.setProperty('--fx-x', `${x.toFixed(1)}px`);
  item.style.setProperty('--fx-y', `${y.toFixed(1)}px`);
  Object.entries(vars).forEach(([name, value]) => item.style.setProperty(name, value));
  const fallback = window.setTimeout(() => removeItem(item), ITEM_FALLBACK_REMOVE_MS);
  item.addEventListener('animationend', () => {
    window.clearTimeout(fallback);
    removeItem(item);
  }, { once: true });
  layer.appendChild(item);
  return true;
}

export interface TypingInsert {
  /** 这次插入了几个字符。 */
  length: number;
  /** 这次插入是不是打完了一个词（结尾是空白、标点，或输入法上屏）。 */
  wordEnd: boolean;
}

/**
 * 字光：刚打出的字下面亮起一道光。晴窗是蓝到粉从左往右铺过去再淡掉；星辉是金线一下点亮、余辉慢慢收。
 * 打完一个词时，光的末尾落一颗小四芒星。返回放出的元素数。
 */
export function renderGlowLine(textarea: HTMLTextAreaElement, insert: TypingInsert): number {
  const endPosition = textarea.selectionEnd ?? textarea.value.length;
  const end = getCaretBox(textarea, endPosition);
  if (!end) return 0;
  const start = getCaretBox(textarea, Math.max(0, endPosition - Math.max(1, insert.length)));
  // 插入跨了行（自动换行或粘贴了多行）：只在当前行的光标前画一小段。
  const sameLine = !!start && Math.abs(start.top - end.top) < 1;
  const fromX = sameLine && start ? Math.min(start.x, end.x) : Math.max(end.x - 10, 0);
  const width = Math.max(4, end.x - fromX);
  const baseline = end.top + end.lineHeight - 1;
  const doc = textarea.ownerDocument;
  let placed = 0;
  if (placeItem(doc, 'line', fromX, baseline, { '--fx-w': `${width.toFixed(1)}px` })) placed += 1;
  if (insert.wordEnd && placeItem(doc, 'tip', end.x + 4, baseline - 1)) placed += 1;
  return placed;
}

const RENDERERS: Record<TypingEffectStyle, (textarea: HTMLTextAreaElement, insert: TypingInsert) => number> = {
  'glow-line': renderGlowLine,
};

export function playTypingEffect(textarea: HTMLTextAreaElement, style: TypingEffectStyle, insert: TypingInsert): number {
  return RENDERERS[style](textarea, insert);
}

/**
 * 给 rootRef 下的聊天输入框（textarea.composer-input）挂上打字特效。
 * 只在设置打开、且系统未要求减少动态效果时出现；输入法组字过程中不放，上屏时放一次。删除和换行不放。
 */
export function useTypingEffect(rootRef: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return undefined;
    let enabled = readTypingEffectEnabled();
    let style = readTypingEffectStyle();
    const reducedMotion = typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-reduced-motion: reduce)')
      : null;

    const targetInput = (target: EventTarget | null): HTMLTextAreaElement | null => (
      target instanceof HTMLTextAreaElement && target.matches(INPUT_SELECTOR) ? target : null
    );
    const canPlay = () => enabled && !reducedMotion?.matches;

    const handleInput = (event: Event) => {
      if (!canPlay()) return;
      const textarea = targetInput(event.target);
      if (!textarea) return;
      const inputEvent = event as InputEvent;
      const inputType = inputEvent.inputType || '';
      if (inputEvent.isComposing || inputType === 'insertCompositionText') return;
      if (!inputType.startsWith('insert') || inputType === 'insertLineBreak' || inputType === 'insertParagraph') return;
      const data = inputEvent.data ?? '';
      playTypingEffect(textarea, style, {
        length: Math.max(1, data.length),
        wordEnd: WORD_END_PATTERN.test(data),
      });
    };
    const handleCompositionEnd = (event: CompositionEvent) => {
      if (!canPlay() || !event.data) return;
      const textarea = targetInput(event.target);
      if (!textarea) return;
      playTypingEffect(textarea, style, { length: event.data.length, wordEnd: true });
    };
    const refresh = () => {
      enabled = readTypingEffectEnabled();
      style = readTypingEffectStyle();
    };
    const handleStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === TYPING_EFFECT_STORAGE_KEY || event.key === TYPING_EFFECT_STYLE_STORAGE_KEY) refresh();
    };

    root.addEventListener('input', handleInput);
    root.addEventListener('compositionend', handleCompositionEnd);
    window.addEventListener('storage', handleStorage);
    window.addEventListener(TYPING_EFFECT_CHANGED_EVENT, refresh);
    return () => {
      root.removeEventListener('input', handleInput);
      root.removeEventListener('compositionend', handleCompositionEnd);
      window.removeEventListener('storage', handleStorage);
      window.removeEventListener(TYPING_EFFECT_CHANGED_EVENT, refresh);
    };
  }, [rootRef]);
}
