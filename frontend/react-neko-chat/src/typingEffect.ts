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
// 动画结束后移除；动画被禁用（不触发 animationend）时用这个兜底。要比最长的动画（字光的词尾星约 1.5s）长。
const ITEM_FALLBACK_REMOVE_MS = 2200;
// 淡出（加 --leaving）的元素：同理的兜底。
const ITEM_LEAVE_FALLBACK_MS = 700;
export const TYPING_EFFECT_LEAVING_CLASS = `${TYPING_EFFECT_ITEM_CLASS}--leaving`;

const INPUT_SELECTOR = 'textarea.composer-input';
// 打完一个词：空白或常见的中英文标点。输入法上屏也算一个词。
const WORD_END_PATTERN = /[\s,.!?;:~，。！？、；：～…）)」』】]$/u;
// 打完一句，打出来就算：全角句末标点、省略号、波浪号。
const SENTENCE_END_PATTERN = /[。！？…~～]$/u;
// 半角的 . ! ? 后面还可能接字（3.14、e.g.、...、?!），要等后面打了空白才算一句。
const SENTENCE_END_HALFWIDTH_PATTERN = /[.!?]$/;
const SENTENCE_BREAK_PATTERN = /[.!?。！？…~～\n]/u;
// 句末标点后面可以跟的收尾符号（引号、括号），判断「这里是不是一句的结尾」时一并跳过。
const SENTENCE_TAIL_PATTERN = /[\s"'”’）)」』】]+$/u;

/** 这段文字是不是停在一句的结尾（末尾的空白、引号、括号不算）。 */
export function endsSentence(text: string): boolean {
  const trimmed = text.replace(SENTENCE_TAIL_PATTERN, '');
  return SENTENCE_END_PATTERN.test(trimmed) || SENTENCE_END_HALFWIDTH_PATTERN.test(trimmed);
}

/**
 * 这次插入是不是打完了一句。before 是插入前光标左边的文字。
 * 全角句末标点打出来就算；半角的 . ! ? 要等接着打了空白才算（「Hello. 」）。
 */
export function isSentenceEndInsert(data: string, before: string): boolean {
  if (SENTENCE_END_PATTERN.test(data)) return true;
  if (data.length === 0 || data.trim() !== '') return false;
  return SENTENCE_END_HALFWIDTH_PATTERN.test(before.replace(SENTENCE_TAIL_PATTERN, ''));
}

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

/** 光标所在的那一行还在输入框的可见范围里（输入框滚动后，滚出去的行上不放特效）。 */
export function isCaretVisible(textarea: HTMLTextAreaElement, caret: CaretBox): boolean {
  const rect = textarea.getBoundingClientRect();
  const middle = caret.top + caret.lineHeight / 2;
  return middle >= rect.top && middle <= rect.bottom;
}

/** 光标位置，只在那一行看得见时给。 */
function getVisibleCaretBox(textarea: HTMLTextAreaElement, position: number): CaretBox | null {
  const caret = getCaretBox(textarea, position);
  return caret && isCaretVisible(textarea, caret) ? caret : null;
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

/** 让元素淡出后再移除（样式见 styles.css 的 --leaving），不在屏幕上一下没了。 */
function fadeOutItem(item: HTMLElement): void {
  if (!item.isConnected) return;
  item.classList.add(TYPING_EFFECT_LEAVING_CLASS);
  const fallback = window.setTimeout(() => removeItem(item), ITEM_LEAVE_FALLBACK_MS);
  item.addEventListener('animationend', (event) => {
    if (event.target !== item) return;
    window.clearTimeout(fallback);
    removeItem(item);
  });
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
  /** 删了字（退格、Delete、剪切）。 */
  onDelete?(textarea: HTMLTextAreaElement): void;
  /** 输入法开始组字：先别因为「停顿」放特效（组字中的字还没上屏）。 */
  onCompositionStart?(): void;
  /** 输入法组字中又按了键：人还在打字，不算停顿。 */
  onCompositionUpdate?(): void;
  /** 组字取消了（没有上屏任何字）：组字前攒的那一段照常按停顿收尾。 */
  onCompositionCancel?(): void;
  /** 收掉还挂在屏幕上的常驻元素和计时器（关掉开关、换样式、卸载时）。 */
  dispose(): void;
}

// ── 字光 ─────────────────────────────────────────────────────────
// 打字时光标前拖着一道光，整条只有一个元素。（以前是每个字下面一段、各自亮起各自淡，
// 连起来是一排明暗不一的碎光，在正看着的字底下一直闪，看久了晃眼。）
// 光头跟着光标走（有过渡，不跳），尾巴最长 GLOW_TRAIL_MAX_PX、往左渐隐；停下来 GLOW_TRAIL_IDLE_MS 后尾巴往光头收、淡掉。
// 换了行、光标跳到光尾前面、换了输入框：旧的那道收掉，从新位置重新拖。删字时光头跟着退。
// 打完一个词，光头落一颗小四芒星。
export const GLOW_TRAIL_MAX_PX = 140;
export const GLOW_TRAIL_IDLE_MS = 700;
// 输入法组字中光不收（字还没上屏）；但组字停太久（人走开了）也收掉。
const GLOW_TRAIL_COMPOSING_MS = 4000;
// 两颗词尾星至少隔这么久：长按空格、连打标点时不一串星叠在一起。
export const GLOW_TIP_MIN_GAP_MS = 180;

export function createGlowLineEffect(): TypingEffectInstance {
  let trail: HTMLElement | null = null;
  let target: HTMLTextAreaElement | null = null;
  // 光尾、光头的横坐标，光所在那一行的上沿。
  let tail = 0;
  let headX = 0;
  let lineTop = 0;
  let idleTimer: ReturnType<typeof setTimeout> | null = null;
  let lastTipAt = -Infinity;

  const clearIdle = () => {
    if (idleTimer !== null) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  };

  // 收掉这道光（尾巴往光头收、淡掉）。
  const retire = () => {
    clearIdle();
    if (trail) fadeOutItem(trail);
    trail = null;
  };

  const armIdle = (ms: number) => {
    clearIdle();
    idleTimer = setTimeout(retire, ms);
  };

  const onTrailLine = (textarea: HTMLTextAreaElement, caret: CaretBox) => (
    !!trail && trail.isConnected && target === textarea && Math.abs(lineTop - caret.top) < 1
  );

  const setShape = (head: CaretBox) => {
    headX = head.x;
    if (!trail) return;
    trail.style.setProperty('--fx-x', `${tail.toFixed(1)}px`);
    trail.style.setProperty('--fx-w', `${Math.max(4, head.x - tail).toFixed(1)}px`);
  };

  return {
    onInsert: (textarea, insert) => {
      const endPosition = textarea.selectionEnd ?? textarea.value.length;
      const head = getVisibleCaretBox(textarea, endPosition);
      if (!head) {
        retire();
        return;
      }
      const baseline = head.top + head.lineHeight - 1;
      const doc = textarea.ownerDocument;
      // 这次插入的第一个字在哪。正好接在光头上（同一行、同一位置）才接着拖；
      // 光标被点到别处再打字，就重新起一道，不把中间的字也拖上。
      const from = getCaretBox(textarea, Math.max(0, endPosition - Math.max(1, insert.length)));
      const continues = !!from && onTrailLine(textarea, from) && onTrailLine(textarea, head)
        && Math.abs(from.x - headX) < 2 && head.x > headX;
      if (continues) {
        tail = Math.max(tail, head.x - GLOW_TRAIL_MAX_PX);
        setShape(head);
      } else {
        retire();
        const layer = ensureLayer(doc);
        // 从这次插入的第一个字起头；插入跨了行（自动换行、粘贴多行）就从光标前一小段起头。
        const startX = from && Math.abs(from.top - head.top) < 1 ? Math.min(from.x, head.x - 4) : head.x - 10;
        tail = Math.max(startX, head.x - GLOW_TRAIL_MAX_PX, textarea.getBoundingClientRect().left);
        lineTop = head.top;
        target = textarea;
        // 和播完就走的元素共用同一个上限。
        if (layer && layer.childElementCount < TYPING_EFFECT_MAX_ITEMS) {
          trail = createItem(doc, 'trail', tail, baseline, {});
          setShape(head);
          layer.appendChild(trail);
        }
      }
      const now = Date.now();
      if (insert.wordEnd && now - lastTipAt >= GLOW_TIP_MIN_GAP_MS) {
        lastTipAt = now;
        placeItem(doc, 'tip', head.x + 4, baseline - 1);
      }
      armIdle(GLOW_TRAIL_IDLE_MS);
    },
    onDelete: (textarea) => {
      if (!trail || target !== textarea) return;
      const head = getVisibleCaretBox(textarea, textarea.selectionEnd ?? textarea.value.length);
      // 退到光尾前面、退回上一行了：这道光收掉。
      if (!head || !onTrailLine(textarea, head) || head.x > headX || head.x - tail < 4) {
        retire();
        return;
      }
      setShape(head);
      armIdle(GLOW_TRAIL_IDLE_MS);
    },
    onCompositionStart: () => {
      if (trail) armIdle(GLOW_TRAIL_COMPOSING_MS);
    },
    onCompositionUpdate: () => {
      if (trail) armIdle(GLOW_TRAIL_COMPOSING_MS);
    },
    onCompositionCancel: () => {
      if (trail) armIdle(GLOW_TRAIL_IDLE_MS);
    },
    dispose: () => {
      clearIdle();
      if (trail) removeItem(trail);
      trail = null;
      target = null;
    },
  };
}

// ── 星芒 ─────────────────────────────────────────────────────────
// 不是每个字冒一颗星：打字时光标右上方挂着一颗小星，打得越多、越快，它攒得越大越亮（charge 0..1）；
// 停下来（STARBURST_IDLE_MS 没有新输入）或打完一句时，它迸开：星辉是过曝、星芒伸长、散出小星点，
// 晴窗是轻轻转四分之一圈、身后一团柔光漫开。打完一句时还有一道流光从句首扫到句尾。删字时星跟着光标退、攒的掉一些，停下来只悄悄收起。
export const STARBURST_IDLE_MS = 650;
// 每打一个字攒多少；两次按键（输入法组字中的按键也算）间隔越久，之前攒的掉得越多，隔太久就从头攒。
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
  let lastActivityAt = 0;
  let star: HTMLElement | null = null;
  let target: HTMLTextAreaElement | null = null;
  let idleTimer: ReturnType<typeof setTimeout> | null = null;
  // 最后一下是删字：停下来时星悄悄收起，不迸开（删字不是「打完了」）。
  let settleQuietly = false;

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

  // 不迸开，让攒着的星淡出。
  const settleStar = () => {
    clearIdle();
    charge = 0;
    settleQuietly = false;
    if (star) fadeOutItem(star);
    star = null;
  };

  const caretOf = (textarea: HTMLTextAreaElement) => getVisibleCaretBox(textarea, textarea.selectionEnd ?? textarea.value.length);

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

  // 一道流光从句首扫到句末标点（不含后面跟着的空白、引号、括号）。句子跨了行就只扫当前这一行。
  const placeStreak = (textarea: HTMLTextAreaElement, before: string) => {
    const sentenceEnd = before.replace(SENTENCE_TAIL_PATTERN, '').length;
    const tail = getVisibleCaretBox(textarea, sentenceEnd);
    if (!tail) return;
    const start = getCaretBox(textarea, findSentenceStart(textarea.value, sentenceEnd));
    const rect = textarea.getBoundingClientRect();
    const left = start && Math.abs(start.top - tail.top) < 1
      ? start.x
      : rect.left + (parseFloat(getComputedStyle(textarea).paddingLeft) || 0);
    const width = tail.x - left;
    if (width <= 8) return;
    placeItem(textarea.ownerDocument, 'streak', left, tail.top, {
      '--fx-w': `${width.toFixed(1)}px`,
      '--fx-h': `${tail.lineHeight.toFixed(1)}px`,
    });
  };

  // 迸开。光标停在一句的结尾时（刚打完一句，或「Hello.」后停下），附带一道扫过整句的流光。
  const release = () => {
    clearIdle();
    settleQuietly = false;
    const textarea = target;
    const power = charge;
    charge = 0;
    const anchor = star;
    star = null;
    // 发出去了（输入框已清空）或输入框不见了：攒的星淡出，不在旧位置炸开。
    if (!textarea || !textarea.isConnected || textarea.value.length === 0) {
      if (anchor) fadeOutItem(anchor);
      return;
    }
    const endPosition = textarea.selectionEnd ?? textarea.value.length;
    const caret = getVisibleCaretBox(textarea, endPosition);
    if (anchor) removeItem(anchor);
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
    const before = textarea.value.slice(0, endPosition);
    if (endsSentence(before)) placeStreak(textarea, before);
  };

  // 停下来 STARBURST_IDLE_MS 后收尾：最后一下是打字就迸开，是删字就悄悄收起。
  const armIdle = () => {
    clearIdle();
    idleTimer = setTimeout(() => (settleQuietly ? settleStar() : release()), STARBURST_IDLE_MS);
  };

  return {
    onInsert: (textarea, insert) => {
      const now = Date.now();
      const elapsed = lastActivityAt ? now - lastActivityAt : Infinity;
      lastActivityAt = now;
      // 停了一会儿再打：之前攒的掉一些；停太久就从头攒。
      const kept = elapsed >= STARBURST_CHARGE_KEEP_MS ? 0 : charge * (1 - elapsed / STARBURST_CHARGE_KEEP_MS / 2);
      charge = Math.min(1, kept + STARBURST_CHARGE_PER_CHAR * Math.max(1, insert.length));
      settleQuietly = false;
      if (target && target !== textarea) dropStar();
      target = textarea;
      const caret = caretOf(textarea);
      if (!caret) {
        dropStar();
        return;
      }
      updateStar(textarea, caret);
      if (insert.sentenceEnd) {
        release();
        return;
      }
      armIdle();
    },
    onDelete: (textarea) => {
      // 没挂着星（刚迸开过，或还没开始打）就不管。
      if (!star || target !== textarea) return;
      lastActivityAt = Date.now();
      // 删一下掉一个字的量，星跟着光标退回去；删光了就收起。
      charge = Math.max(0, charge - STARBURST_CHARGE_PER_CHAR);
      const caret = caretOf(textarea);
      if (charge < 0.01 || textarea.value.length === 0 || !caret) {
        settleStar();
        return;
      }
      settleQuietly = true;
      updateStar(textarea, caret);
      armIdle();
    },
    onCompositionStart: () => {
      // 组字期间不迸开；上屏时 onInsert 会重新计时。组字的按键也算在打字，攒的不掉。
      clearIdle();
      lastActivityAt = Date.now();
    },
    onCompositionUpdate: () => {
      lastActivityAt = Date.now();
    },
    onCompositionCancel: () => {
      if (!star) return;
      armIdle();
    },
    dispose: () => {
      clearIdle();
      dropStar();
      charge = 0;
      lastActivityAt = 0;
      settleQuietly = false;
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
 * 只在设置打开、且系统未要求减少动态效果时出现；输入法组字过程中不放，上屏时放一次。换行不放；删除不放新特效（星芒里挂着的星会跟着退）。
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
    // 特效等到下一帧再放：这一下输入框可能要变高、滚动（React 在事件之后才重新排版），
    // 等它排好再量光标，特效才落在字上，不会先出现在旧位置。按事件的先后依次放。
    // 同一帧里连着的几次插入并成一次：到下一帧时光标已经在最后，分开放的话每次都量在同一个位置上。
    type Pending =
      | { kind: 'insert'; textarea: HTMLTextAreaElement; insert: TypingInsert }
      | { kind: 'call'; run: (fx: TypingEffectInstance) => void };
    let queue: Pending[] = [];
    let frame: number | null = null;
    const flush = () => {
      frame = null;
      const pending = queue;
      queue = [];
      if (!canPlay()) return;
      pending.forEach((item) => {
        if (item.kind === 'insert') effect.onInsert(item.textarea, item.insert);
        else item.run(effect);
      });
    };
    const schedule = () => {
      if (frame === null) frame = window.requestAnimationFrame(flush);
    };
    const defer = (run: (fx: TypingEffectInstance) => void) => {
      queue.push({ kind: 'call', run });
      schedule();
    };
    const deferInsert = (textarea: HTMLTextAreaElement, insert: TypingInsert) => {
      const last = queue[queue.length - 1];
      if (last?.kind === 'insert' && last.textarea === textarea) {
        last.insert = {
          length: last.insert.length + insert.length,
          wordEnd: last.insert.wordEnd || insert.wordEnd,
          sentenceEnd: last.insert.sentenceEnd || insert.sentenceEnd,
        };
      } else {
        queue.push({ kind: 'insert', textarea, insert });
      }
      schedule();
    };
    const play = (textarea: HTMLTextAreaElement, data: string, committed: boolean) => {
      // 插入前光标左边是什么，要在事件当下就取（下一帧之前可能又打了字）。
      const end = textarea.selectionEnd ?? textarea.value.length;
      const before = textarea.value.slice(0, Math.max(0, end - data.length));
      const insert: TypingInsert = {
        length: Math.max(1, data.length),
        wordEnd: committed || WORD_END_PATTERN.test(data),
        sentenceEnd: isSentenceEndInsert(data, before),
      };
      deferInsert(textarea, insert);
    };

    const handleInput = (event: Event) => {
      if (!canPlay()) return;
      const textarea = targetInput(event.target);
      if (!textarea) return;
      const inputEvent = event as InputEvent;
      const inputType = inputEvent.inputType || '';
      if (inputEvent.isComposing || inputType === 'insertCompositionText') return;
      if (inputType.startsWith('delete')) {
        defer((fx) => fx.onDelete?.(textarea));
        return;
      }
      if (!inputType.startsWith('insert') || inputType === 'insertLineBreak' || inputType === 'insertParagraph') return;
      play(textarea, inputEvent.data ?? '', false);
    };
    const handleCompositionStart = (event: CompositionEvent) => {
      if (!targetInput(event.target)) return;
      defer((fx) => fx.onCompositionStart?.());
    };
    const handleCompositionUpdate = (event: CompositionEvent) => {
      if (!targetInput(event.target)) return;
      defer((fx) => fx.onCompositionUpdate?.());
    };
    const handleCompositionEnd = (event: CompositionEvent) => {
      const textarea = targetInput(event.target);
      if (!textarea) return;
      if (!event.data) {
        defer((fx) => fx.onCompositionCancel?.());
        return;
      }
      if (!canPlay()) return;
      play(textarea, event.data, true);
    };

    root.addEventListener('input', handleInput);
    root.addEventListener('compositionstart', handleCompositionStart);
    root.addEventListener('compositionupdate', handleCompositionUpdate);
    root.addEventListener('compositionend', handleCompositionEnd);
    window.addEventListener(TYPING_EFFECT_CHANGED_EVENT, refresh);
    return () => {
      root.removeEventListener('input', handleInput);
      root.removeEventListener('compositionstart', handleCompositionStart);
      root.removeEventListener('compositionupdate', handleCompositionUpdate);
      root.removeEventListener('compositionend', handleCompositionEnd);
      window.removeEventListener(TYPING_EFFECT_CHANGED_EVENT, refresh);
      if (frame !== null) window.cancelAnimationFrame(frame);
      queue = [];
      effect.dispose();
    };
  }, [rootRef]);
}
