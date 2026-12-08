import { useEffect } from 'react';
import type { RefObject } from 'react';

// 聊天栏「打字特效」。
//
// 开关和样式在对话设置里（chatTypingEffectEnabled / chatTypingEffectStyle），由设置窗口「外观」分区
// （static/avatar/avatar-ui-menu.js appendTypingEffectRows）经读写层写入，和别的设置一起存到服务端。
// 宿主页的 static/app/app-state.js 把它们挂成 window 上的同名全局；static/app/app-settings.js 在本页保存、
// 别的窗口同步过来、服务端合并（桌面端独立的完整聊天窗在另一个存储分区里，只能靠这条）之后发
// TYPING_EFFECT_CHANGED_EVENT。React 不持有这份状态，也不因它重渲染：每次输入时直接读全局的当前值。
//
// 动效按设计语言（docs/design/ui-overhaul/00-design-language.md「三、动效」）分日夜：
// 晴窗是「漫」（铺过去、慢慢淡），星辉是「点」（一下点亮、余辉慢慢收）。两边的差别全在 styles.css 里按
// [data-theme="dark"] 分开写；颜色只用样式库的变量（--nk-lit 等），换配色时自动跟着换。
export const TYPING_EFFECT_ENABLED_SETTING = 'chatTypingEffectEnabled';
export const TYPING_EFFECT_STYLE_SETTING = 'chatTypingEffectStyle';
export const TYPING_EFFECT_CHANGED_EVENT = 'neko-chat-typing-effect-changed';

// 可选的样式。加一种：在这里登记、在 EFFECTS 里给它一个工厂，再在这几处的样式名单里加上同名的一项：
// 设置窗口（avatar-ui-menu.js 的 TYPING_EFFECT_STYLES）、读写层（app-settings-store.js）、
// app-settings.js 的 _CHAT_TYPING_EFFECT_STYLES、后端 utils/conversation_settings_constants.py 的 CHAT_TYPING_EFFECT_STYLES。
export const TYPING_EFFECT_STYLES = ['glow-line', 'starburst'] as const;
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
// 打完一句：句末标点。
const SENTENCE_END_PATTERN = /[.!?。！？…~～]$/u;
const SENTENCE_BREAK_PATTERN = /[.!?。！？…~～\n]/u;

function readSetting(key: string): unknown {
  return (window as unknown as Record<string, unknown>)[key];
}

export function readTypingEffectEnabled(): boolean {
  // 默认关闭：只有设置里明确是 true 才开启（宿主页还没加载设置时也算关）。
  return readSetting(TYPING_EFFECT_ENABLED_SETTING) === true;
}

export function readTypingEffectStyle(): TypingEffectStyle {
  const stored = readSetting(TYPING_EFFECT_STYLE_SETTING);
  return typeof stored === 'string' && (TYPING_EFFECT_STYLES as readonly string[]).includes(stored)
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

function createItem(doc: Document, variant: string, x: number, y: number, vars: Record<string, string>): HTMLElement {
  const item = doc.createElement('span');
  item.className = `${TYPING_EFFECT_ITEM_CLASS} ${TYPING_EFFECT_ITEM_CLASS}--${variant}`;
  item.style.setProperty('--fx-x', `${x.toFixed(1)}px`);
  item.style.setProperty('--fx-y', `${y.toFixed(1)}px`);
  Object.entries(vars).forEach(([name, value]) => item.style.setProperty(name, value));
  return item;
}

/** 往特效层里放一个播完就走的元素，位置和其余参数写成 CSS 变量。层满了返回 false。 */
function placeItem(doc: Document, variant: string, x: number, y: number, vars: Record<string, string> = {}): boolean {
  const layer = ensureLayer(doc);
  if (!layer) return false;
  if (layer.childElementCount >= TYPING_EFFECT_MAX_ITEMS) return false;
  const item = createItem(doc, variant, x, y, vars);
  const fallback = window.setTimeout(() => removeItem(item), ITEM_FALLBACK_REMOVE_MS);
  item.addEventListener('animationend', (event) => {
    // 只认元素自己的动画结束（子元素冒上来的不算）。
    if (event.target !== item) return;
    window.clearTimeout(fallback);
    removeItem(item);
  });
  layer.appendChild(item);
  return true;
}

export interface TypingInsert {
  /** 这次插入了几个字符。 */
  length: number;
  /** 这次插入是不是打完了一个词（结尾是空白、标点，或输入法上屏）。 */
  wordEnd: boolean;
  /** 这次插入是不是打完了一句（结尾是句末标点）。 */
  sentenceEnd: boolean;
}

export interface TypingEffectInstance {
  onInsert(textarea: HTMLTextAreaElement, insert: TypingInsert): void;
  /** 输入法开始组字：先别因为「停顿」放特效（组字中的字还没上屏）。 */
  onCompositionStart?(): void;
  /** 组字取消了（没有上屏任何字）：组字前攒的那一段照常按停顿收尾。 */
  onCompositionCancel?(): void;
  /** 收掉还挂在屏幕上的常驻元素和计时器（关掉开关、换样式、卸载时）。 */
  dispose(): void;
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

function createGlowLineEffect(): TypingEffectInstance {
  return {
    onInsert: (textarea, insert) => {
      renderGlowLine(textarea, insert);
    },
    dispose: () => {},
  };
}

// ── 星芒 ─────────────────────────────────────────────────────────
// 不是每个字冒一颗星：打字时光标右上方挂着一颗小星，打得越多、越快，它攒得越大越亮（charge 0..1）；
// 停下来（STARBURST_IDLE_MS 没有新输入）或打完一句时，它迸开：星辉是过曝、星芒伸长、散出小星点，
// 晴窗是轻轻转四分之一圈、身后一团柔光漫开。打完一句时还有一道流光从句首扫到句尾。
export const STARBURST_IDLE_MS = 650;
// 每打一个字攒多少；两次输入间隔越久，之前攒的掉得越多，隔太久就从头攒。
const STARBURST_CHARGE_PER_CHAR = 0.1;
const STARBURST_CHARGE_KEEP_MS = 1400;

/** 当前这一句从哪个字符开始：往回找到上一个句末标点或换行。 */
export function findSentenceStart(value: string, end: number): number {
  // 跳过刚打的句末标点本身。
  let index = end - 1;
  while (index >= 0 && SENTENCE_BREAK_PATTERN.test(value[index] ?? '')) index -= 1;
  for (; index >= 0; index -= 1) {
    if (SENTENCE_BREAK_PATTERN.test(value[index] ?? '')) return index + 1;
  }
  return 0;
}

export function createStarburstEffect(): TypingEffectInstance {
  let charge = 0;
  let lastInsertAt = 0;
  let star: HTMLElement | null = null;
  let target: HTMLTextAreaElement | null = null;
  let idleTimer: ReturnType<typeof setTimeout> | null = null;

  const clearIdle = () => {
    if (idleTimer !== null) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  };

  const dropStar = () => {
    if (star) removeItem(star);
    star = null;
  };

  // 挂在光标右上方那颗攒着的星。位置、大小、亮度都跟着 charge 变（CSS 里有过渡）。
  const updateStar = (textarea: HTMLTextAreaElement, caret: CaretBox) => {
    const doc = textarea.ownerDocument;
    const layer = ensureLayer(doc);
    if (!layer) return;
    const x = caret.x + 6;
    const y = caret.top + 2;
    if (!star || !star.isConnected) {
      // 和播完就走的元素共用同一个上限：层满了就先不挂，下一次输入再试。
      if (layer.childElementCount >= TYPING_EFFECT_MAX_ITEMS) {
        star = null;
        return;
      }
      star = createItem(doc, 'charge', x, y, {});
      layer.appendChild(star);
    } else {
      star.style.setProperty('--fx-x', `${x.toFixed(1)}px`);
      star.style.setProperty('--fx-y', `${y.toFixed(1)}px`);
    }
    star.style.setProperty('--fx-c', charge.toFixed(3));
  };

  // 迸开。sentence：这一句打完了，附带一道扫过整句的流光。
  const release = (sentence: boolean) => {
    clearIdle();
    const textarea = target;
    const power = charge;
    charge = 0;
    const anchor = star;
    star = null;
    if (anchor) removeItem(anchor);
    // 发出去了（输入框已清空）或输入框不见了：攒的星悄悄收掉，不在旧位置炸开。
    if (!textarea || !textarea.isConnected || textarea.value.length === 0) return;
    const endPosition = textarea.selectionEnd ?? textarea.value.length;
    const caret = getCaretBox(textarea, endPosition);
    if (!caret) return;
    const doc = textarea.ownerDocument;
    const x = caret.x + 6;
    const y = caret.top + 2;
    const level = Math.max(0.25, power);
    const vars = { '--fx-c': level.toFixed(3) };
    placeItem(doc, 'bloom', x, y, vars);
    placeItem(doc, 'rays', x, y, vars);
    placeItem(doc, 'burst', x, y, vars);
    // 散出去的小星点：攒得越满越多（晴窗的样式里不显示，见 styles.css）。
    const sparks = 2 + Math.round(level * 4);
    for (let index = 0; index < sparks; index += 1) {
      const angle = ((index / sparks) * 360 + Math.random() * 30) * (Math.PI / 180);
      const reach = 10 + level * 14 + Math.random() * 4;
      placeItem(doc, 'spark', x, y, {
        '--fx-dx': `${(Math.cos(angle) * reach).toFixed(1)}px`,
        '--fx-dy': `${(Math.sin(angle) * reach).toFixed(1)}px`,
      });
    }
    if (sentence) {
      const startPosition = findSentenceStart(textarea.value, endPosition);
      const start = getCaretBox(textarea, startPosition);
      // 句子跨了行：流光只扫当前这一行（从输入框内容的左边开始）。
      const rect = textarea.getBoundingClientRect();
      const left = start && Math.abs(start.top - caret.top) < 1
        ? start.x
        : rect.left + (parseFloat(getComputedStyle(textarea).paddingLeft) || 0);
      const width = caret.x - left;
      if (width > 8) {
        placeItem(doc, 'streak', left, caret.top, {
          '--fx-w': `${width.toFixed(1)}px`,
          '--fx-h': `${caret.lineHeight.toFixed(1)}px`,
        });
      }
    }
  };

  return {
    onInsert: (textarea, insert) => {
      const now = Date.now();
      const elapsed = lastInsertAt ? now - lastInsertAt : Infinity;
      lastInsertAt = now;
      // 停了一会儿再打：之前攒的掉一些；停太久就从头攒。
      const kept = elapsed >= STARBURST_CHARGE_KEEP_MS ? 0 : charge * (1 - elapsed / STARBURST_CHARGE_KEEP_MS / 2);
      charge = Math.min(1, kept + STARBURST_CHARGE_PER_CHAR * Math.max(1, insert.length));
      if (target && target !== textarea) dropStar();
      target = textarea;
      const caret = getCaretBox(textarea, textarea.selectionEnd ?? textarea.value.length);
      if (!caret) {
        dropStar();
        return;
      }
      updateStar(textarea, caret);
      clearIdle();
      if (insert.sentenceEnd) {
        release(true);
        return;
      }
      idleTimer = setTimeout(() => release(false), STARBURST_IDLE_MS);
    },
    onCompositionStart: () => {
      // 组字期间不迸开；上屏时 onInsert 会重新计时。
      clearIdle();
    },
    onCompositionCancel: () => {
      if (!star) return;
      clearIdle();
      idleTimer = setTimeout(() => release(false), STARBURST_IDLE_MS);
    },
    dispose: () => {
      clearIdle();
      dropStar();
      charge = 0;
      target = null;
    },
  };
}

const EFFECTS: Record<TypingEffectStyle, () => TypingEffectInstance> = {
  'glow-line': createGlowLineEffect,
  starburst: createStarburstEffect,
};

export function createTypingEffect(style: TypingEffectStyle): TypingEffectInstance {
  return EFFECTS[style]();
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
    let effect = createTypingEffect(style);
    const reducedMotion = typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-reduced-motion: reduce)')
      : null;

    const targetInput = (target: EventTarget | null): HTMLTextAreaElement | null => (
      target instanceof HTMLTextAreaElement && target.matches(INPUT_SELECTOR) ? target : null
    );
    const refresh = () => {
      enabled = readTypingEffectEnabled();
      const nextStyle = readTypingEffectStyle();
      if (nextStyle !== style || !enabled) {
        effect.dispose();
        style = nextStyle;
        effect = createTypingEffect(style);
      }
    };
    // 事件是为了关掉、换样式时及时收掉常驻的星；放特效前再对一次当前值兜底（万一哪条同步路没发事件）。
    const canPlay = () => {
      if (enabled !== readTypingEffectEnabled() || style !== readTypingEffectStyle()) refresh();
      return enabled && !reducedMotion?.matches;
    };
    const play =(textarea: HTMLTextAreaElement, data: string, committed: boolean) => {
      effect.onInsert(textarea, {
        length: Math.max(1, data.length),
        wordEnd: committed || WORD_END_PATTERN.test(data),
        sentenceEnd: SENTENCE_END_PATTERN.test(data),
      });
    };

    const handleInput = (event: Event) => {
      if (!canPlay()) return;
      const textarea = targetInput(event.target);
      if (!textarea) return;
      const inputEvent = event as InputEvent;
      const inputType = inputEvent.inputType || '';
      if (inputEvent.isComposing || inputType === 'insertCompositionText') return;
      if (!inputType.startsWith('insert') || inputType === 'insertLineBreak' || inputType === 'insertParagraph') return;
      play(textarea, inputEvent.data ?? '', false);
    };
    const handleCompositionStart = (event: CompositionEvent) => {
      if (!targetInput(event.target)) return;
      effect.onCompositionStart?.();
    };
    const handleCompositionEnd = (event: CompositionEvent) => {
      const textarea = targetInput(event.target);
      if (!textarea) return;
      if (!event.data) {
        effect.onCompositionCancel?.();
        return;
      }
      if (!canPlay()) return;
      play(textarea, event.data, true);
    };

    root.addEventListener('input', handleInput);
    root.addEventListener('compositionstart', handleCompositionStart);
    root.addEventListener('compositionend', handleCompositionEnd);
    window.addEventListener(TYPING_EFFECT_CHANGED_EVENT, refresh);
    return () => {
      root.removeEventListener('input', handleInput);
      root.removeEventListener('compositionstart', handleCompositionStart);
      root.removeEventListener('compositionend', handleCompositionEnd);
      window.removeEventListener(TYPING_EFFECT_CHANGED_EVENT, refresh);
      effect.dispose();
    };
  }, [rootRef]);
}
