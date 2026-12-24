import { useEffect } from 'react';
import type { RefObject } from 'react';
import { i18n } from '../i18n';

// 聊天栏「打字特效」。
//
// 开关和样式在对话设置里（chatTypingEffectEnabled / chatTypingEffectStyle），由设置窗口「外观」分区
// （static/avatar/avatar-ui-menu.js appendTypingEffectRows）经读写层写入，和别的设置一起存到服务端。
// 宿主页的 app-shell（foundation/app-state.ts、settings/app-settings-store.ts）把它们挂成 window 上的同名全局；settings/app-settings.ts 在本页保存、
// 别的窗口同步过来、服务端合并（桌面端独立的完整聊天窗在另一个存储分区里，只能靠这条）之后发
// TYPING_EFFECT_CHANGED_EVENT。React 不持有这份状态，也不因它重渲染：每次输入时直接读全局的当前值。
//
// 动效按设计语言（docs/design/ui-overhaul/00-design-language.md「三、动效」）分日夜：
// 晴窗是「漫」（铺过去、慢慢淡），星辉是「点」（一下点亮、余辉慢慢收）。两边的差别全在 styles/typing-effect.css 里按
// [data-theme="dark"] 分开写；颜色只用样式库的变量（--nk-lit 等），换配色时自动跟着换。
export const TYPING_EFFECT_ENABLED_SETTING = 'chatTypingEffectEnabled';
export const TYPING_EFFECT_STYLE_SETTING = 'chatTypingEffectStyle';
export const TYPING_EFFECT_CHANGED_EVENT = 'neko-chat-typing-effect-changed';
// 聊天栏发出消息时在挂特效的根元素上派发（见 notifyTypingEffectSend）。
export const TYPING_EFFECT_SEND_EVENT = 'neko-chat-typing-effect-send';

// 可选的样式。加一种：在这里登记、在 EFFECTS 里给它一个工厂，再在这几处的样式名单里加上同名的一项：
// 设置窗口（avatar-ui-menu.js 的 TYPING_EFFECT_STYLES）、读写层（app-settings-store.ts）、
// app-settings.ts 的 _CHAT_TYPING_EFFECT_STYLES、后端 utils/conversation_settings_constants.py 的 CHAT_TYPING_EFFECT_STYLES。
export const TYPING_EFFECT_STYLES = ['glow-line', 'starburst', 'combo', 'paw', 'notes'] as const;
export type TypingEffectStyle = typeof TYPING_EFFECT_STYLES[number];
export const DEFAULT_TYPING_EFFECT_STYLE: TypingEffectStyle = 'glow-line';

export const TYPING_EFFECT_LAYER_CLASS = 'neko-typing-effect-layer';
export const TYPING_EFFECT_ITEM_CLASS = 'neko-typing-fx';

// 同一时刻最多存活的特效元素数：连按或长粘贴时不再继续叠加。
export const TYPING_EFFECT_MAX_ITEMS = 40;
// 动画结束后移除；动画被禁用（不触发 animationend）时用这个兜底。要比最长的动画（猫爪 1.8s）长。
const ITEM_FALLBACK_REMOVE_MS = 2200;
// 淡出（加 --leaving）的元素：同理的兜底。
const ITEM_LEAVE_FALLBACK_MS = 700;
// 发送时还没播完的特效快进几倍：最长的约 1s，快进后 0.25s 内收完。
const SEND_HURRY_RATE = 4;
export const TYPING_EFFECT_LEAVING_CLASS = `${TYPING_EFFECT_ITEM_CLASS}--leaving`;

const INPUT_SELECTOR = 'textarea.composer-input';
// 打完一个词：空白或常见的标点，八种语言的都算上（中日的全角标点、俄语/西语/葡语的 » 、各种收尾的引号括号）。
// 不算 ’：智能标点会把 don’t 里的撇号换成它，和半角的 ' 一样多半在词中间。输入法上屏一般也算一个词，例外见 isWordEndInsert。
const WORD_END_PATTERN = /[\s,.!?;:~，。！？、；：～…）)\]}」』】》〉”»]$/u;
// 中文、日文的输入法一次上屏的是词或句，上屏就算打完一个词。
const CJK_WORD_PATTERN = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u;
// 韩文的输入法一个音节上屏一次，词靠空格分开：上屏的音节还在词中间。
const HANGUL_END_PATTERN = /\p{Script=Hangul}$/u;
// 死键配不上后面的字母时，符号和字母一起上屏（it 后面打 's）：还在词中间。
const DEAD_KEY_PAIR_PATTERN = /^['"`´^~¨]\p{L}$/u;
// 打完一句，打出来就算：全角句末标点、省略号、波浪号。
const SENTENCE_END_PATTERN = /[。！？…~～]$/u;
// 半角的 . ! ? 后面还可能接字（3.14、e.g.、...、?!），要等后面打了空白才算一句。
const SENTENCE_END_HALFWIDTH_PATTERN = /[.!?]$/;
const SENTENCE_BREAK_PATTERN = /[.!?。！？…~～\n]/u;
// 半角的 . ! ? 后面跟着这些（或到头了）才是一句的结尾：3.14、e.g 里的点不是。
const SENTENCE_BREAK_FOLLOW_PATTERN = /[\s"'”’）)\]」』】》〉».!?]/u;
// 句末标点后面可以跟的收尾符号（引号、括号），判断「这里是不是一句的结尾」时一并跳过。
const SENTENCE_TAIL_CHAR_PATTERN = /[\s"'”’）)\]」』】》〉»]/u;

/** 去掉末尾的空白和收尾符号。从后往前数，不用「+$」的正则：粘进来一大段空白时那样会反复重扫，卡住输入。 */
function trimSentenceTail(text: string): string {
  let end = text.length;
  while (end > 0 && SENTENCE_TAIL_CHAR_PATTERN.test(text[end - 1])) end -= 1;
  return text.slice(0, end);
}

/** 有几个字：生僻字（𠮷）、拆开写的 é 都算一个。 */
function countChars(text: string): number {
  return Array.from(text.normalize('NFC')).length;
}

/** 这段文字是不是停在一句的结尾（末尾的空白、引号、括号不算）。 */
export function endsSentence(text: string): boolean {
  const trimmed = trimSentenceTail(text);
  return SENTENCE_END_PATTERN.test(trimmed) || SENTENCE_END_HALFWIDTH_PATTERN.test(trimmed);
}

/**
 * 这次插入是不是打完了一个词。committed 是输入法上屏（含死键拼字，见下）。
 * 空白、标点结尾都算；中文、日文上屏算（一次上屏的是词）。
 * 韩文一个音节上屏一次，西语、葡语用死键拼出来的 á、ã、ê 这类单个字母也走组字上屏：
 * 这两种都还在词中间，要等空格、标点（和打英文一样）。输入法里直接回车上屏的一串字母算一个词。
 */
export function isWordEndInsert(data: string, committed: boolean): boolean {
  if (WORD_END_PATTERN.test(data)) return true;
  if (!committed || data.length === 0) return false;
  if (HANGUL_END_PATTERN.test(data)) return false;
  return CJK_WORD_PATTERN.test(data) || (countChars(data) > 1 && !DEAD_KEY_PAIR_PATTERN.test(data));
}

/**
 * 这次插入是不是打完了一句。before 是插入前光标左边的文字。
 * 全角句末标点打出来就算；半角的 . ! ? 要等接着打了空白才算（「Hello. 」），后面再补的空白不重复算。
 */
export function isSentenceEndInsert(data: string, before: string): boolean {
  if (SENTENCE_END_PATTERN.test(data)) return true;
  if (data.length === 0 || data.trim() !== '' || /\s$/u.test(before)) return false;
  return SENTENCE_END_HALFWIDTH_PATTERN.test(trimSentenceTail(before));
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

type Box = { left: number; top: number; right: number; bottom: number; width: number; height: number };

/** 减掉元素身上正播着的 translate，得到它停下来时在哪。 */
function withoutTranslate(element: HTMLElement): Box {
  const { left, top, right, bottom, width, height } = element.getBoundingClientRect();
  const [dx = 0, dy = 0] = (getComputedStyle(element).translate ?? '').split(' ').map((part) => parseFloat(part) || 0);
  return { left: left - dx, top: top - dy, right: right - dx, bottom: bottom - dy, width, height };
}

/**
 * 输入框最后停在哪。小窗多出一行时，输入框是先摆好、再用 translate 从下面滑上去的（约 0.36 秒），
 * 特效放下后不会再跟着走：按滑到一半的位置放，就低了一整行。所以量位置一律用这个，同一次比较里也都是同一种坐标。
 */
const inputBox = (textarea: HTMLTextAreaElement): Box => withoutTranslate(textarea);

/** 文本里第 position 个字符前的光标位置（视口坐标，按输入框停下来时算）。输入框不可见时返回 null。 */
export function getCaretBox(textarea: HTMLTextAreaElement, position: number): CaretBox | null {
  const doc = textarea.ownerDocument;
  const view = doc.defaultView;
  if (!doc.body || !view) return null;
  const rect = inputBox(textarea);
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

  const textBefore = textarea.value.slice(0, position);
  mirror.textContent = textBefore;
  const marker = doc.createElement('span');
  // 标记后面跟上剩余文本，换行位置才和真实输入框一致。后面没有字时标记留空：放一个字的话，
  // 这一行正好打满（比如行尾的空格）时它会被挤到下一行，光标其实还在这一行。只有刚换行（或还没有字）才要一个字把那一行撑出来。
  marker.textContent = textarea.value.slice(position) || (textBefore && !textBefore.endsWith('\n') ? '' : '.');
  mirror.appendChild(marker);
  doc.body.appendChild(mirror);
  const markerLeft = marker.offsetLeft;
  const markerTop = marker.offsetTop;
  mirror.remove();

  const fontSize = parseFloat(computed.fontSize) || 14;
  const lineHeight = parseFloat(computed.lineHeight) || fontSize * 1.34;
  // 一行打满后再打的空格挂在行尾外面，光标不跟过去：最多到字能排到的右边（再往右是留给按钮的内边距）。
  const textRight = rect.right - (parseFloat(computed.borderRightWidth) || 0) - (parseFloat(computed.paddingRight) || 0);
  return {
    x: Math.max(Math.min(rect.left + markerLeft - textarea.scrollLeft, textRight), rect.left),
    top: rect.top + markerTop - textarea.scrollTop,
    lineHeight,
  };
}

/** 光标所在的那一行还在输入框的可见范围里（输入框滚动后，滚出去的行上不放特效）。 */
export function isCaretVisible(textarea: HTMLTextAreaElement, caret: CaretBox): boolean {
  const rect = inputBox(textarea);
  const middle = caret.top + caret.lineHeight / 2;
  return middle >= rect.top && middle <= rect.bottom;
}

/** 光标位置，只在那一行看得见时给。 */
function getVisibleCaretBox(textarea: HTMLTextAreaElement, position: number): CaretBox | null {
  const caret = getCaretBox(textarea, position);
  return caret && isCaretVisible(textarea, caret) ? caret : null;
}

/** 第一行看得见的字的上沿（输入框滚动后，就是输入框的上沿）。 */
function getTextTop(textarea: HTMLTextAreaElement): number {
  const rect = inputBox(textarea);
  const computed = getComputedStyle(textarea);
  const inset = (parseFloat(computed.borderTopWidth) || 0) + (parseFloat(computed.paddingTop) || 0);
  return Math.max(rect.top, rect.top + inset - textarea.scrollTop);
}

/** 光标上面还有看得见的一行字：往上冒的特效会压到它，要让开。 */
export function hasLineAbove(textarea: HTMLTextAreaElement, caret: CaretBox): boolean {
  return caret.top - getTextTop(textarea) > caret.lineHeight / 2;
}

// 打的是标点、输入法上屏这类后面没有空白的：落在词尾往前这么多。
const GAP_AHEAD_PX = 2;

/** 词后空隙的正中：这次插入末尾的空白从哪到哪，取中间；没有空白（标点、输入法上屏）就在词尾往前一点。 */
function gapCenter(textarea: HTMLTextAreaElement, position: number, caret: CaretBox, text: string | undefined): number {
  const trailing = text ? text.length - text.trimEnd().length : 0;
  if (trailing === 0) return caret.x + GAP_AHEAD_PX;
  const start = getCaretBox(textarea, Math.max(0, position - trailing));
  // 空白跨了行（自动换行把它挤到了下一行）：就在光标前一点。
  if (!start || Math.abs(start.top - caret.top) >= 1 || start.x > caret.x) return caret.x - GAP_AHEAD_PX;
  return (start.x + caret.x) / 2;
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

/**
 * 现在是不是星辉（和样式里的 [data-theme="dark"] 看同一处）。散开的星芒、小星点、碎屑只有星辉画得出来：
 * 晴窗下它们是 display: none，动画不跑、播完的事件不来，只会占着名额等兜底计时，把后面看得见的特效挤掉，所以不放。
 */
function isStarlit(doc: Document): boolean {
  return Boolean(doc.body?.closest('[data-theme="dark"]'));
}

function removeItem(item: HTMLElement): void {
  const layer = item.parentElement;
  item.remove();
  // 最后一个消失后把图层也撤掉，不常驻 DOM。
  if (layer && layer.childElementCount === 0) layer.remove();
}

/** 让元素淡出后再移除（样式见 styles/typing-effect.css 的 --leaving），不在屏幕上一下没了。 */
function fadeOutItem(item: HTMLElement, fallbackMs = ITEM_LEAVE_FALLBACK_MS): void {
  if (!item.isConnected) return;
  item.classList.add(TYPING_EFFECT_LEAVING_CLASS);
  const fallback = window.setTimeout(() => removeItem(item), fallbackMs);
  item.addEventListener('animationend', (event) => {
    if (!isOwnAnimationEnd(event, item)) return;
    window.clearTimeout(fallback);
    removeItem(item);
  });
}

/**
 * 是不是元素自己的动画播完了：子元素冒上来的不算，元素的 ::before / ::after 播完的也不算
 * （伪元素的 animationend 也派发在元素自己身上，只是带着 pseudoElement）。
 */
function isOwnAnimationEnd(event: Event, item: HTMLElement): boolean {
  return event.target === item && !(event as AnimationEvent).pseudoElement;
}

function createItem(doc: Document, variant: string, x: number, y: number, vars: Record<string, string>): HTMLElement {
  const item = doc.createElement('span');
  item.className = `${TYPING_EFFECT_ITEM_CLASS} ${TYPING_EFFECT_ITEM_CLASS}--${variant}`;
  item.style.setProperty('--fx-x', `${x.toFixed(1)}px`);
  item.style.setProperty('--fx-y', `${y.toFixed(1)}px`);
  Object.entries(vars).forEach(([name, value]) => item.style.setProperty(name, value));
  return item;
}

/** 往特效层里放一个播完就走的元素，位置和其余参数写成 CSS 变量。层满了返回 null。 */
function placeItem(doc: Document, variant: string, x: number, y: number, vars: Record<string, string> = {}): HTMLElement | null {
  const layer = ensureLayer(doc);
  if (!layer) return null;
  if (layer.childElementCount >= TYPING_EFFECT_MAX_ITEMS) return null;
  const item = createItem(doc, variant, x, y, vars);
  const fallback = window.setTimeout(() => removeItem(item), ITEM_FALLBACK_REMOVE_MS);
  item.addEventListener('animationend', (event) => {
    if (!isOwnAnimationEnd(event, item)) return;
    window.clearTimeout(fallback);
    removeItem(item);
  });
  layer.appendChild(item);
  return item;
}

/** 屏幕上的特效一起平移（输入框被别的东西顶开了）。 */
function shiftItems(doc: Document, dx: number, dy: number): void {
  const items = Array.from(doc.querySelectorAll<HTMLElement>(`.${TYPING_EFFECT_LAYER_CLASS} > .${TYPING_EFFECT_ITEM_CLASS}`));
  // 输入框是一下子挪过去的，特效也一下子跟上，不走位置的过渡（正在淡出的除外：停掉过渡它就一下没了）。
  const instant = items.filter((item) => !item.classList.contains(TYPING_EFFECT_LEAVING_CLASS));
  instant.forEach((item) => { item.style.transition = 'none'; });
  items.forEach((item) => {
    const x = parseFloat(item.style.getPropertyValue('--fx-x')) || 0;
    const y = parseFloat(item.style.getPropertyValue('--fx-y')) || 0;
    item.style.setProperty('--fx-x', `${(x + dx).toFixed(1)}px`);
    item.style.setProperty('--fx-y', `${(y + dy).toFixed(1)}px`);
  });
  // 让新位置先算进去，再把过渡还回来。
  if (instant.length > 0) void instant[0].offsetWidth;
  instant.forEach((item) => { item.style.transition = ''; });
}

/** 消息发出去了：还在播的这几种特效加快播完，不挂在空了的输入框上（快进而不是换动画，不会跳一下）。 */
function hurryItems(doc: Document, variants: readonly string[]): void {
  const selector = variants.map((variant) => `.${TYPING_EFFECT_LAYER_CLASS} > .${TYPING_EFFECT_ITEM_CLASS}--${variant}`).join(',');
  doc.querySelectorAll<HTMLElement>(selector).forEach((item) => {
    if (typeof item.getAnimations !== 'function') return;
    item.getAnimations().forEach((animation) => animation.updatePlaybackRate(SEND_HURRY_RATE));
  });
}

export interface TypingInsert {
  /** 这次插入了几个字符。 */
  length: number;
  /** 这次插入是不是打完了一个词（见 isWordEndInsert：韩文音节、死键拼出来的字母上屏不算）。 */
  wordEnd: boolean;
  /** 这次插入是不是打完了一句（结尾是句末标点）。 */
  sentenceEnd: boolean;
  /** 这次插入是不是输入法上屏（不是粘贴、拖放这类一下塞进来的）。 */
  committed?: boolean;
  /** 插入的文字（同一帧里连着的几次拼起来）。 */
  text?: string;
  /** 同一帧里并起来的是哪几次（只有一次时不给）：画一次就够，但连击要一次一次地算。 */
  strokes?: readonly TypingStroke[];
}

type TypingStroke = Pick<TypingInsert, 'length' | 'committed' | 'text'>;

export interface TypingEffectInstance {
  onInsert(textarea: HTMLTextAreaElement, insert: TypingInsert): void;
  /** 删了字（退格、Delete、剪切）。 */
  onDelete?(textarea: HTMLTextAreaElement): void;
  /** 输入法开始组字：先别因为「停顿」放特效（组字中的字还没上屏）。 */
  onCompositionStart?(): void;
  /** 输入法组字中又按了键：人还在打字，不算停顿。 */
  onCompositionUpdate?(textarea: HTMLTextAreaElement): void;
  /** 组字取消了（没有上屏任何字）：组字前攒的那一段照常按停顿收尾。 */
  onCompositionCancel?(): void;
  /** 输入框滚动了：钉在屏幕上的特效不会跟着走，挪了位的要收掉或挪过去。 */
  onScroll?(textarea: HTMLTextAreaElement): void;
  /** 输入框整个挪了地方（大小没变）：屏幕上的特效已经跟着平移了，自己记着的坐标也要挪同样多。 */
  onShift?(textarea: HTMLTextAreaElement, dx: number, dy: number): void;
  /** 正在发出去：onSend 要等到下一帧，这之间先别让计时器把要结算的东西收掉。 */
  onSendStart?(): void;
  /** 消息发出去了（回车或点发送）。 */
  onSend?(): void;
  /** 聊天条开始收起来了：挂着的收掉，不留在原处。没写的按 onSend 收。 */
  onFold?(): void;
  /** 收掉还挂在屏幕上的常驻元素和计时器（关掉开关、换样式、卸载时）。 */
  dispose(): void;
}

// ── 字光 ─────────────────────────────────────────────────────────
// 打字时光标前拖着一道光，整条只有一个元素。（以前是每个字下面一段、各自亮起各自淡，
// 连起来是一排明暗不一的碎光，在正看着的字底下一直闪，看久了晃眼。）
// 光头跟着光标走（有过渡，不跳），尾巴最长 GLOW_TRAIL_MAX_PX、往左渐隐；停下来 GLOW_TRAIL_IDLE_MS 后尾巴往光头收、淡掉。
// 还没淡完就在原处接着打（或开始组字）：同一道光重新亮起来。另起一道的话，新的头上又有一段渐隐，
// 和旧的接在一起看得出缺口，像两张贴片拼的。
// 换了行、光标跳到光尾前面、换了输入框：旧的那道收掉，从新位置重新拖。删字时光头跟着退。
// 打完一个词，词后空隙的正下方落一颗小四芒星：在光带上原地亮一下，不往上飘，下一个词的首字母不会被它压住。
// 消息发出去了，光和星马上收走。
export const GLOW_TRAIL_MAX_PX = 140;
export const GLOW_TRAIL_IDLE_MS = 700;
// 输入法组字中光不收（字还没上屏）；但组字停太久（人走开了）也收掉。
const GLOW_TRAIL_COMPOSING_MS = 4000;
// 两颗词尾星至少隔这么久：长按空格、连打标点时不一串星叠在一起。
export const GLOW_TIP_MIN_GAP_MS = 180;
// 停下来后多久淡完、拿掉（比样式里 --leaving 的过渡长一点点）。
const GLOW_TRAIL_FADE_MS = 480;
// 光在行的下沿再往下一点：不横穿字脚（手写体的字脚正好在行的下沿）。
const GLOW_DROP_PX = 1;
// 词尾星的中心在光带下面一点：星的上尖刚好够到字脚。
const GLOW_TIP_DROP_PX = 2;

export function createGlowLineEffect(): TypingEffectInstance {
  let trail: HTMLElement | null = null;
  let target: HTMLTextAreaElement | null = null;
  // 光尾、光头的横坐标，光所在那一行的上沿。
  let tail = 0;
  let headX = 0;
  let lineTop = 0;
  let idleTimer: ReturnType<typeof setTimeout> | null = null;
  // 停下来、正在淡的那道什么时候拿掉。不是 null 就是正在淡，还能重新亮起来。
  let fadeTimer: ReturnType<typeof setTimeout> | null = null;
  let lastTipAt = -Infinity;

  const clearIdle = () => {
    if (idleTimer !== null) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  };

  // 停下来了：尾巴往光头收、淡掉。淡完之前还认得它，接着打能重新亮起来。
  const rest = () => {
    clearIdle();
    if (!trail || fadeTimer !== null) return;
    const fading = trail;
    fading.classList.add(TYPING_EFFECT_LEAVING_CLASS);
    fadeTimer = setTimeout(() => {
      removeItem(fading);
      // 这时可能已经另起了一道，别把新的那道的记号清掉。
      if (trail === fading) {
        trail = null;
        fadeTimer = null;
      }
    }, GLOW_TRAIL_FADE_MS);
  };

  const wake = () => {
    if (fadeTimer !== null) clearTimeout(fadeTimer);
    fadeTimer = null;
    trail?.classList.remove(TYPING_EFFECT_LEAVING_CLASS);
  };

  // 不要这道了：照样淡掉，但不再接它。
  const retire = () => {
    rest();
    trail = null;
    fadeTimer = null;
  };

  const armIdle = (ms: number) => {
    clearIdle();
    idleTimer = setTimeout(rest, ms);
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

  const composing = () => {
    // 光还在淡、又正好在光头上开始组字：现在就亮回来，等上屏时它早淡完了。
    if (trail && target && fadeTimer !== null) {
      const caret = getVisibleCaretBox(target, target.selectionEnd ?? target.value.length);
      if (!caret || !onTrailLine(target, caret) || Math.abs(caret.x - headX) >= 2) return;
      wake();
    }
    if (trail) armIdle(GLOW_TRAIL_COMPOSING_MS);
  };

  return {
    onInsert: (textarea, insert) => {
      const endPosition = textarea.selectionEnd ?? textarea.value.length;
      const head = getVisibleCaretBox(textarea, endPosition);
      if (!head) {
        retire();
        return;
      }
      const baseline = head.top + head.lineHeight + GLOW_DROP_PX;
      const doc = textarea.ownerDocument;
      // 这次插入的第一个字在哪。正好接在光头上（同一行、同一位置）才接着拖；
      // 光标被点到别处再打字，就重新起一道，不把中间的字也拖上。
      const from = getCaretBox(textarea, Math.max(0, endPosition - Math.max(1, insert.length)));
      const continues = !!from && onTrailLine(textarea, from) && onTrailLine(textarea, head)
        // 行尾挂着的空格不会让光标再往右：停在原处也算接着拖。
        && Math.abs(from.x - headX) < 2 && head.x >= headX;
      if (continues) {
        wake();
        tail = Math.max(tail, head.x - GLOW_TRAIL_MAX_PX);
        setShape(head);
      } else {
        retire();
        const layer = ensureLayer(doc);
        // 从这次插入的第一个字起头；插入跨了行（自动换行、粘贴多行）就从光标前一小段起头。
        const startX = from && Math.abs(from.top - head.top) < 1 ? Math.min(from.x, head.x - 4) : head.x - 10;
        tail = Math.max(startX, head.x - GLOW_TRAIL_MAX_PX, inputBox(textarea).left);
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
        placeItem(doc, 'tip', gapCenter(textarea, endPosition, head, insert.text), baseline + GLOW_TIP_DROP_PX);
      }
      armIdle(GLOW_TRAIL_IDLE_MS);
    },
    onDelete: (textarea) => {
      if (!trail || fadeTimer !== null || target !== textarea) return;
      const head = getVisibleCaretBox(textarea, textarea.selectionEnd ?? textarea.value.length);
      // 退到光尾前面、退回上一行了：这道光收掉。
      if (!head || !onTrailLine(textarea, head) || head.x > headX || head.x - tail < 4) {
        retire();
        return;
      }
      setShape(head);
      armIdle(GLOW_TRAIL_IDLE_MS);
    },
    onScroll: (textarea) => {
      if (!trail || target !== textarea) return;
      const head = getVisibleCaretBox(textarea, textarea.selectionEnd ?? textarea.value.length);
      if (!head || !onTrailLine(textarea, head)) retire();
    },
    onShift: (textarea, dx, dy) => {
      if (target !== textarea) return;
      tail += dx;
      headX += dx;
      lineTop += dy;
    },
    onCompositionStart: composing,
    onCompositionUpdate: () => {
      if (trail && fadeTimer === null) armIdle(GLOW_TRAIL_COMPOSING_MS);
    },
    onCompositionCancel: () => {
      if (trail && fadeTimer === null) armIdle(GLOW_TRAIL_IDLE_MS);
    },
    onSend: () => {
      retire();
      if (target) hurryItems(target.ownerDocument, ['tip']);
    },
    dispose: () => {
      clearIdle();
      if (fadeTimer !== null) clearTimeout(fadeTimer);
      fadeTimer = null;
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
// 上面还有一行字时，星挪到光标右边的空处、迸开的也小一圈（STARBURST_TIGHT_SCALE），不压上一行。消息发出去了马上收走。
export const STARBURST_IDLE_MS = 650;
// 每打一个字攒多少；两次按键（输入法组字中的按键也算）间隔越久，之前攒的掉得越多，隔太久就从头攒。
const STARBURST_CHARGE_PER_CHAR = 0.1;
const STARBURST_CHARGE_KEEP_MS = 1400;
const STARBURST_TIGHT_SCALE = 0.6;

/** 当前这一句从哪个字符开始：往回找到上一个句末标点或换行。 */
export function findSentenceStart(value: string, end: number): number {
  // 跳过刚打的句末标点本身。
  let index = end - 1;
  while (index >= 0 && SENTENCE_BREAK_PATTERN.test(value[index] ?? '')) index -= 1;
  for (; index >= 0; index -= 1) {
    if (!SENTENCE_BREAK_PATTERN.test(value[index])) continue;
    if (SENTENCE_END_HALFWIDTH_PATTERN.test(value[index]) && !SENTENCE_BREAK_FOLLOW_PATTERN.test(value[index + 1] ?? ' ')) continue;
    return index + 1;
  }
  return 0;
}

export function createStarburstEffect(canPlay: () => boolean = () => true): TypingEffectInstance {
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

  // 星放在哪、迸开多大：平时在光标右上方；上面还有一行字，就放到光标右边、这一行的正中
  // （光标后面还有字时右边没有空处，位置不变，只缩小）。
  const starSpot = (textarea: HTMLTextAreaElement, caret: CaretBox) => {
    const usual = { x: caret.x + 6, y: caret.top + 2, scale: 1 };
    if (!hasLineAbove(textarea, caret)) return usual;
    const next = textarea.value[textarea.selectionEnd ?? textarea.value.length];
    if (next !== undefined && next !== '\n') return { ...usual, scale: STARBURST_TIGHT_SCALE };
    return { x: caret.x + 14, y: caret.top + caret.lineHeight / 2, scale: STARBURST_TIGHT_SCALE };
  };

  // 挂在光标右上方那颗攒着的星。位置、大小、亮度都跟着 charge 变（CSS 里有过渡）。
  const updateStar = (textarea: HTMLTextAreaElement, caret: CaretBox) => {
    const doc = textarea.ownerDocument;
    const layer = ensureLayer(doc);
    if (!layer) return;
    const { x, y } = starSpot(textarea, caret);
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
    const sentenceEnd = trimSentenceTail(before).length;
    const tail = getVisibleCaretBox(textarea, sentenceEnd);
    if (!tail) return;
    const start = getCaretBox(textarea, findSentenceStart(textarea.value, sentenceEnd));
    const rect = inputBox(textarea);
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
    const { x, y, scale } = starSpot(textarea, caret);
    const level = Math.max(0.25, power);
    const vars = { '--fx-c': level.toFixed(3), '--fx-k': String(scale) };
    placeItem(doc, 'bloom', x, y, vars);
    const starlit = isStarlit(doc);
    if (starlit) placeItem(doc, 'rays', x, y, vars);
    placeItem(doc, 'burst', x, y, vars);
    // 散出去的小星点：攒得越满越多（只有星辉有）。
    const sparks = starlit ? 2 + Math.round(level * 4) : 0;
    for (let index = 0; index < sparks; index += 1) {
      const angle = ((index / sparks) * 360 + Math.random() * 30) * (Math.PI / 180);
      const reach = (10 + level * 14 + Math.random() * 4) * scale;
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
    idleTimer = setTimeout(() => (settleQuietly || !canPlay() ? settleStar() : release()), STARBURST_IDLE_MS);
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
      // 没在攒（刚迸开过，或还没开始打）就不管。层满了没挂上星、但还等着迸开的，一样算删字。
      if (target !== textarea || (!star && idleTimer === null)) return;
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
    onScroll: (textarea) => {
      if (!star || target !== textarea) return;
      const caret = caretOf(textarea);
      if (caret) updateStar(textarea, caret);
      else settleStar();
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
    onSend: () => {
      settleStar();
      lastActivityAt = 0;
      if (target) hurryItems(target.ownerDocument, ['burst', 'bloom', 'rays', 'spark', 'streak']);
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

// ── 连击 ─────────────────────────────────────────────────────────
// 有打击感的打字：每按一下，输入框像键帽一样往下一沉再弹回来（只上下、约 1px，不乱晃，看着的字才稳），计数弹一下；
// 光标处不画东西（每下都炸一圈太花、也没意思）。输入框的边随评级慢慢热起来（aura），一眼就知道打到哪了，不用去看计数；
// 连着打不停，输入框右上角外面的连击数一路往上涨，评级 C → B → A → S → SS → SSS 跟着升，
// 每升一级「砸」一下（沉得更深、评级字放大落回、身后一圈光漫开）。连击数下面一条细条是剩下的时间（过半才显眼，不一直催人），
// 停下来 COMBO_TIMEOUT_MS 没再打，连击就断了：计数往下掉着淡出。删字不加连击，也不续时间。
// 输入法：组字时输入框里显示的拼音字母还不是字，按键只续时间，不沉、不加连击（一个词要按好几下，下下都动太累）；
// 上屏时才沉一下，按上屏了几个字算。
// 输入法一次上屏一长串（COMBO_CRIT_MIN_CHARS 字起）是「暴击」：按字数翻倍加连击，光标处往右迸出一把冲击线，计数上方跳出「暴击 +N」。
// 回车发出去就结算（见 settle）：输入框往上一顶、扫过一道光，计数定格后往上飘走，破了这一页的最高连击亮「新纪录」。
// 都不画在字上：暴击的冲击线只往光标右边的空处射、很快就散；计数挂在输入框外面，输入框变高、变宽时跟着走。
export const COMBO_TIMEOUT_MS = 3000;
// 连击到这么多才把计数亮出来（零星打一两个字不弹东西）。
export const COMBO_SHOW_AT = 3;
// 一次粘贴、拖放最多算几下（一大段只算一小下，不能一下刷上去）。
const COMBO_MAX_HITS_PER_INSERT = 3;
// 评级门槛按一条聊天消息的长度定：平时一句十来个字到 B，一段话到 A、S，认真写一大段才上 SS、SSS。
export const COMBO_GRADES = [
  { min: 4, grade: 'C' },
  { min: 8, grade: 'B' },
  { min: 15, grade: 'A' },
  { min: 25, grade: 'S' },
  { min: 40, grade: 'SS' },
  { min: 60, grade: 'SSS' },
] as const;
// 按键的手感：输入框往下沉多少（px）：平时、每升一级加多少、一次上屏多个字时每多一个字加多少、封顶；升级时；暴击时往左退多少
// （冲击线往右射，框往左让，像有后坐力）。都不大：框里是正在看的字。
const COMBO_PRESS_BASE_PX = 0.8;
const COMBO_PRESS_STEP_PX = 0.1;
const COMBO_PRESS_PER_HIT_PX = 0.2;
const COMBO_PRESS_MAX_PX = 1.6;
const COMBO_PRESS_TIER_UP_PX = 2.4;
const COMBO_RECOIL_PX = 3;
const COMBO_PRESS_MS = 150;
const COMBO_PRESS_HARD_MS = 280;
// 一次加得多（暴击）时，计数一格一格滚上去：每格多久、最多几格。
const COMBO_ROLL_STEP_MS = 28;
const COMBO_ROLL_MAX_STEPS = 8;
// 上面还有一行字时，暴击的冲击线缩到几成。
const COMBO_CRIT_TIGHT_SCALE = 0.6;
// 暴击射出几道光、张开多大一扇（度）。
const COMBO_CRIT_RAYS = 8;
const COMBO_CRIT_FAN_DEG = 116;
// 输入法一次上屏几个字起算暴击，暴击最多算几下（不是暴击的上屏也按这个封顶）。
export const COMBO_CRIT_MIN_CHARS = 4;
export const COMBO_CRIT_MAX_HITS = 16;
// 结算的计数定格再飘走，比一般的淡出长（见 styles/typing-effect.css 的 neko-typing-combo-sent）。
const COMBO_SETTLE_FALLBACK_MS = 1200;

/** 连击数对应第几级评级（-1 是还没到 C）。 */
export function comboTier(combo: number): number {
  let tier = -1;
  COMBO_GRADES.forEach((entry, index) => {
    if (combo >= entry.min) tier = index;
  });
  return tier;
}

/** 重新播一遍元素上的 CSS 动画（同一个 class 去掉再加回）。 */
function replayClass(element: HTMLElement, className: string): void {
  element.classList.remove(className);
  void element.offsetWidth;
  element.classList.add(className);
}

// 小窗多出一行时输入框往上滑的那个动画（App.tsx 里起的名字）。
const ROW_SLIDE_ANIMATION_ID = 'compact-input-rows';

// 每个输入框正在播的那次「沉一下」。
const presses = new WeakMap<HTMLElement, Animation>();

/**
 * 输入框沉一下再弹回来（沉得快、回得软；星辉回来时轻轻过头一点，晴窗没有回弹，停在原位）。上一下还没播完就从它现在的位置接着沉，
 * 打得再快也是连着的起伏，不会每按一下都跳回原位重来。用单独的 translate 属性，不覆盖元素自己的 transform。
 * 小窗正在往上滑出新的一行时不沉：那也是动 translate，后起的会盖住先起的，字会先跳上去、又掉下来。
 */
function press(textarea: HTMLTextAreaElement, dx: number, dy: number, duration: number): void {
  const target = textarea.closest<HTMLElement>('.composer-input-shell') ?? textarea;
  if (typeof target.animate !== 'function') return;
  if (target.getAnimations?.().some((animation) => animation.id === ROW_SLIDE_ANIMATION_ID)) return;
  const running = presses.get(target);
  const current = running ? getComputedStyle(target).translate : '';
  running?.cancel();
  const at = (scale: number) => `${(dx * scale).toFixed(2)}px ${(dy * scale).toFixed(2)}px`;
  presses.set(target, target.animate([
    { translate: current && current !== 'none' ? current : '0px 0px', easing: 'cubic-bezier(0.2, 0.8, 0.4, 1)' },
    { translate: at(1), offset: 0.25, easing: 'cubic-bezier(0.4, 0, 0.3, 1)' },
    { translate: at(isStarlit(textarea.ownerDocument) ? -0.18 : 0), offset: 0.7, easing: 'ease-in-out' },
    { translate: '0px 0px' },
  ], { duration }));
}

/** 全是 ASCII（英文字母、数字、半角标点）：输入法直接上屏的英文，不是选出来的字。 */
function isPlainAscii(text: string): boolean {
  for (let index = 0; index < text.length; index += 1) {
    if (text.charCodeAt(index) > 0x7f) return false;
  }
  return true;
}

/**
 * 输入框（或包着它的外壳、外框）不动时在哪：正沉着、正往上滑的那一截减掉，挂在它边上的计数和光才不跟着抖。
 * 外壳和外框自己可能本来就有 translate，只在正沉着的时候减。
 */
function restingBox(element: HTMLElement): Box {
  if (element instanceof HTMLTextAreaElement) return inputBox(element);
  return presses.get(element)?.playState === 'running' ? withoutTranslate(element) : element.getBoundingClientRect();
}

/** 发送时输入框往上一顶（像把消息推出去）。 */
function kick(textarea: HTMLTextAreaElement): void {
  const target = textarea.closest<HTMLElement>('.composer-input-shell') ?? textarea;
  if (typeof target.animate !== 'function') return;
  presses.get(target)?.cancel();
  target.animate([
    { translate: '0 0' },
    { translate: '0 -3px' },
    ...(isStarlit(textarea.ownerDocument) ? [{ translate: '0 1px' }] : []),
    { translate: '0 0' },
  ], { duration: 220, easing: 'ease-out' });
}

export function createComboEffect(): TypingEffectInstance {
  let combo = 0;
  let tier = -1;
  // 这一页里发出去的消息最高打到过多少连击（结算时破了就亮「新纪录」）。
  let best = 0;
  let target: HTMLTextAreaElement | null = null;
  let counter: HTMLElement | null = null;
  // 输入框边上的一圈光，随评级热起来。
  let aura: HTMLElement | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let rollTimer: ReturnType<typeof setTimeout> | null = null;

  const clearRoll = () => {
    if (rollTimer !== null) clearTimeout(rollTimer);
    rollTimer = null;
  };

  const clearTimer = () => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  };

  // 计数亮着时盯着输入框的大小（打到换行会变高），变了就把计数挪回右上角，不等下一次按键。
  let resizeObserver: ResizeObserver | null = null;

  // 光圈要贴着看得见的那个框：小窗里输入框自己没有边和圆角，外面那条胶囊才有。
  const frameOf = (textarea: HTMLTextAreaElement) =>
    textarea.closest<HTMLElement>('.composer-input-shell, .compact-chat-surface-frame') ?? textarea;
  const boxOf = (textarea: HTMLTextAreaElement) => textarea.closest<HTMLElement>('.composer-input-shell') ?? textarea;

  // 光贴着输入框的边。
  const placeAura = (textarea: HTMLTextAreaElement) => {
    if (!aura) return;
    const shell = frameOf(textarea);
    const box = restingBox(shell);
    aura.style.setProperty('--fx-x', `${box.left.toFixed(1)}px`);
    aura.style.setProperty('--fx-y', `${box.top.toFixed(1)}px`);
    aura.style.setProperty('--fx-w', `${box.width.toFixed(1)}px`);
    aura.style.setProperty('--fx-h', `${box.height.toFixed(1)}px`);
    aura.style.setProperty('--fx-r', getComputedStyle(shell).borderRadius || '0px');
  };

  // 从 C 级起亮，级别越高越亮（颜色和计数同一套，见样式里的 data-tier）。
  const showAura = (textarea: HTMLTextAreaElement) => {
    if (tier < 0) return;
    if (!aura || !aura.isConnected) {
      const layer = ensureLayer(textarea.ownerDocument);
      if (!layer || layer.childElementCount >= TYPING_EFFECT_MAX_ITEMS) return;
      aura = createItem(textarea.ownerDocument, 'aura', 0, 0, {});
      placeAura(textarea);
      layer.prepend(aura);
    }
    aura.dataset.tier = String(tier);
    aura.style.setProperty('--fx-c', ((tier + 1) / COMBO_GRADES.length).toFixed(2));
  };

  // 计数：加一两下直接换；一次加得多就一格一格滚上去。
  const setCount = (element: HTMLElement, from: number) => {
    clearRoll();
    const to = combo;
    const steps = Math.min(COMBO_ROLL_MAX_STEPS, to - from);
    if (steps <= COMBO_MAX_HITS_PER_INSERT) {
      element.textContent = String(to);
      return;
    }
    let step = 0;
    const tick = () => {
      step += 1;
      element.textContent = String(Math.round(from + ((to - from) * step) / steps));
      rollTimer = step < steps ? setTimeout(tick, COMBO_ROLL_STEP_MS) : null;
    };
    tick();
  };

  const anchorCounter = () => {
    if (!counter || !target) return;
    const box = restingBox(boxOf(target));
    if (box.width <= 0 || box.height <= 0) return;
    counter.style.setProperty('--fx-x', `${(box.right - 4).toFixed(1)}px`);
    counter.style.setProperty('--fx-y', `${(box.top - 6).toFixed(1)}px`);
    placeAura(target);
  };

  const followBox = (textarea: HTMLTextAreaElement) => {
    resizeObserver?.disconnect();
    if (typeof ResizeObserver !== 'function') return;
    resizeObserver = new ResizeObserver(() => {
      const { width, height } = boxOf(textarea).getBoundingClientRect();
      // 输入框没了（没经过收起就被拿掉）：连击就此断掉，不把计数和光留在原处。
      if (width <= 0 || height <= 0) breakCombo();
      else anchorCounter();
    });
    resizeObserver.observe(boxOf(textarea));
    // 小窗的外框是慢慢长高的，输入框自己一步到位：光圈贴着外框，外框也要盯。
    if (frameOf(textarea) !== boxOf(textarea)) resizeObserver.observe(frameOf(textarea));
  };

  const reset = () => {
    clearTimer();
    clearRoll();
    if (aura) fadeOutItem(aura);
    aura = null;
    resizeObserver?.disconnect();
    resizeObserver = null;
    counter = null;
    combo = 0;
    tier = -1;
  };

  // 停太久，连击断了：计数轻轻落下去淡出（不是惩罚，不做「碎掉」）。
  const breakCombo = () => {
    if (counter) {
      counter.classList.add(`${TYPING_EFFECT_ITEM_CLASS}--broken`);
      fadeOutItem(counter);
    }
    reset();
  };

  const part = (name: string) => counter?.querySelector<HTMLElement>(`.neko-typing-combo__${name}`) ?? null;

  // 计数挂在输入框外面的右上角，跟着输入框走。
  const showCounter = (textarea: HTMLTextAreaElement, tierUp: boolean, hits: number, isCrit: boolean) => {
    const doc = textarea.ownerDocument;
    const box = restingBox(boxOf(textarea));
    if (!counter || !counter.isConnected) {
      const layer = ensureLayer(doc);
      if (!layer || layer.childElementCount >= TYPING_EFFECT_MAX_ITEMS) {
        counter = null;
        return;
      }
      counter = createItem(doc, 'combo', box.right - 4, box.top - 6, {
        '--fx-t': `${COMBO_TIMEOUT_MS}ms`,
      });
      const make = (name: string) => {
        const span = doc.createElement('span');
        span.className = `neko-typing-combo__${name}`;
        return span;
      };
      const label = make('label');
      label.textContent = i18n('chat.typingCombo', 'Combo');
      counter.append(make('grade'), make('count'), label, make('crit'), make('bar'));
      layer.appendChild(counter);
      followBox(textarea);
    } else {
      anchorCounter();
    }
    const grade = part('grade');
    const count = part('count');
    const crit = part('crit');
    const bar = part('bar');
    if (count) {
      setCount(count, combo - hits);
      count.style.setProperty('--fx-pop', String(1.1 + Math.min(4, hits) * 0.03));
      // 两个动画只留一个：暴击的那个不拿掉，后面普通的按键就弹不起来。
      count.classList.remove('is-hit', 'is-crit');
      replayClass(count, isCrit ? 'is-crit' : 'is-hit');
    }
    if (grade) {
      grade.textContent = tier >= 0 ? COMBO_GRADES[tier].grade : '';
      if (tierUp) replayClass(grade, 'is-up');
    }
    if (crit && isCrit) {
      crit.textContent = `${i18n('chat.typingCrit', 'Crit')} +${hits}`;
      replayClass(crit, 'is-on');
    }
    counter.dataset.tier = String(tier);
    if (bar) replayClass(bar, 'is-running');
    if (tierUp || isCrit) {
      placeItem(doc, 'combo-shock', box.right - 22, box.top - 18);
    }
  };

  // 暴击时光标处的冲击：一把细长的光往右边的空处射，外加几粒碎屑（碎屑只在星辉，见 styles/typing-effect.css）。
  // 只朝右：左边是刚打的字。每道光的长短、快慢、方向都不一样，不是一个印好的图案。级别越高越大。
  const critBurst = (textarea: HTMLTextAreaElement) => {
    const caret = getVisibleCaretBox(textarea, textarea.selectionEnd ?? textarea.value.length);
    if (!caret) return;
    const doc = textarea.ownerDocument;
    const x = caret.x + 2;
    const y = caret.top + caret.lineHeight / 2;
    const power = Math.max(0, tier + 1) / COMBO_GRADES.length;
    const scale = hasLineAbove(textarea, caret) ? COMBO_CRIT_TIGHT_SCALE : 1;
    const burst = placeItem(doc, 'crit', x, y, { '--fx-k': String(scale) });
    for (let index = 0; burst && index < COMBO_CRIT_RAYS; index += 1) {
      const ray = doc.createElement('i');
      ray.className = 'neko-typing-crit__ray';
      // 在右边一扇里大致均匀地分开，各自再偏一点；中间的长，两边的短。
      const spread = (index + 0.5) / COMBO_CRIT_RAYS - 0.5;
      const length = (12 + power * 8 + Math.random() * 18) * (1 - Math.abs(spread) * 0.8) * scale;
      ray.style.setProperty('--ray-a', `${(spread * COMBO_CRIT_FAN_DEG + (Math.random() - 0.5) * 14).toFixed(1)}deg`);
      ray.style.setProperty('--ray-l', `${length.toFixed(1)}px`);
      ray.style.setProperty('--ray-w', `${(2.5 + Math.random() * 2.5).toFixed(1)}px`);
      ray.style.setProperty('--ray-t', `${Math.round(230 + Math.random() * 110)}ms`);
      burst.appendChild(ray);
    }
    const chips = isStarlit(doc) ? 5 : 0;
    for (let index = 0; index < chips; index += 1) {
      const angle = (Math.random() - 0.5) * Math.PI * 0.6;
      const reach = (18 + power * 10 + Math.random() * 8) * scale;
      placeItem(doc, 'chip', x + 6, y, {
        '--fx-dx': `${(Math.cos(angle) * reach).toFixed(1)}px`,
        '--fx-dy': `${(Math.sin(angle) * reach).toFixed(1)}px`,
      });
    }
  };

  const hit = (textarea: HTMLTextAreaElement, hits: number, crit = false) => {
    if (target && target !== textarea) breakCombo();
    target = textarea;
    combo += hits;
    const nextTier = comboTier(combo);
    const tierUp = nextTier > tier;
    tier = nextTier;
    if (crit) critBurst(textarea);
    if (crit) {
      press(textarea, -COMBO_RECOIL_PX, 0, COMBO_PRESS_HARD_MS);
    } else if (tierUp) {
      press(textarea, 0, COMBO_PRESS_TIER_UP_PX, COMBO_PRESS_HARD_MS);
    } else {
      const depth = COMBO_PRESS_BASE_PX + Math.max(0, tier) * COMBO_PRESS_STEP_PX + (hits - 1) * COMBO_PRESS_PER_HIT_PX;
      press(textarea, 0, Math.min(COMBO_PRESS_MAX_PX, depth), COMBO_PRESS_MS);
    }
    if (combo >= COMBO_SHOW_AT) {
      showCounter(textarea, tierUp, hits, crit);
      showAura(textarea);
    }
    clearTimer();
    timer = setTimeout(breakCombo, COMBO_TIMEOUT_MS);
  };

  // 输入法组字时的按键：拼音还没上屏，不沉、不加连击；连击亮着的话续上时间。
  const tap = (textarea: HTMLTextAreaElement) => {
    if (target && target !== textarea) breakCombo();
    target = textarea;
    if (combo === 0) return;
    const bar = part('bar');
    if (bar) replayClass(bar, 'is-running');
    clearTimer();
    timer = setTimeout(breakCombo, COMBO_TIMEOUT_MS);
  };

  // 发出去了：结算。输入框往上一顶、一道光从左扫到右（字已经发走，输入框是空的，不挡什么），
  // 计数定格、评级再砸一下，然后往上飘着淡出；破了这一页的最高连击，「连击」换成「新纪录」。
  // 连击还没亮出来（零星几个字）就只是悄悄清零。
  const settle = () => {
    const textarea = target;
    if (!textarea || !counter || !counter.isConnected || combo < COMBO_SHOW_AT) {
      if (counter) removeItem(counter);
      reset();
      return;
    }
    const doc = textarea.ownerDocument;
    const shell = frameOf(textarea);
    const box = shell.getBoundingClientRect();
    const view = doc.defaultView;
    placeItem(doc, 'sweep', box.left, box.top, {
      '--fx-w': `${box.width.toFixed(1)}px`,
      '--fx-h': `${box.height.toFixed(1)}px`,
      '--fx-r': view ? view.getComputedStyle(shell).borderRadius || '0px' : '0px',
    });
    kick(textarea);
    clearRoll();
    const total = part('count');
    if (total) total.textContent = String(combo);
    const record = best > 0 && combo > best;
    best = Math.max(best, combo);
    const label = part('label');
    if (record && label) label.textContent = i18n('chat.typingComboRecord', 'New record');
    const grade = part('grade');
    if (grade && grade.textContent) replayClass(grade, 'is-up');
    counter.classList.add(`${TYPING_EFFECT_ITEM_CLASS}--sent`);
    if (record) counter.classList.add(`${TYPING_EFFECT_ITEM_CLASS}--record`);
    fadeOutItem(counter, COMBO_SETTLE_FALLBACK_MS);
    reset();
  };

  return {
    onInsert: (textarea, insert) => {
      let hits = 0;
      let crit = false;
      (insert.strokes ?? [insert]).forEach((stroke) => {
        const chars = Math.max(1, stroke.text === undefined ? stroke.length : countChars(stroke.text));
        if (!stroke.committed) {
          // 打字、粘贴、拖放：一次最多算 COMBO_MAX_HITS_PER_INSERT 下（粘贴一大段刷不上去）。
          hits += Math.min(COMBO_MAX_HITS_PER_INSERT, chars);
          return;
        }
        // 输入法上屏：上屏了几个字算几下（组字时的拼音没算过）。
        // 一次上屏 COMBO_CRIT_MIN_CHARS 个字以上是暴击，按字数翻倍算；组字时直接回车上屏的一串英文字母不算暴击。
        const heavy = chars >= COMBO_CRIT_MIN_CHARS && !(stroke.text !== undefined && isPlainAscii(stroke.text));
        crit ||= heavy;
        hits += Math.min(COMBO_CRIT_MAX_HITS, heavy ? chars * 2 : chars);
      });
      hit(textarea, hits, crit);
    },
    onCompositionUpdate: tap,
    // 计数和光圈贴着输入框的边，重新对一次比平移准（输入框可能正往下沉着）。
    onShift: anchorCounter,
    onSendStart: clearTimer,
    onSend: settle,
    onFold: breakCombo,
    dispose: () => {
      clearTimer();
      if (counter) removeItem(counter);
      reset();
      target = null;
    },
  };
}

// ── 猫爪 ─────────────────────────────────────────────────────────
// 打字像一只猫踩过键盘：每打完一个词（空白、标点，或输入法上屏），或连着打英文、数字时手停一下，在词后空隙的正下方、字脚下面落一个小爪印，
// 落点按 PAW_STEPS 四步一轮地换（右上 → 左下 → 左上 → 右下，再回到右上）：上下交替是左右两只脚，
// 前后再错一点，像真的猫一步步往右走，不是一高一低机械地来回跳，看久了不累眼；停一会儿再淡掉。
// 爪尖朝右，上面那只脚微微朝上外八、下面那只朝下外八，左右对称。落下时还带一点往前（往右）的冲劲（见 styles/typing-effect.css）。
// 晴窗是轻轻踩下去、软着陆不回弹；星辉是啪地按上去，按上的那一刻爪印微微一沉、过曝、一圈金光散开。
// 落下来的量和设计语言 3.3「猫爪记号」用同一套变量（--nk-paw-drop / --nk-paw-tilt / --nk-paw-from），见 styles/typing-effect.css。
// 字删掉了，那段上的爪印跟着抬起来（略放大、往上、淡出，比踩下去快，同 3.3 的取消勾选）；消息发出去了，剩下的爪印也一起抬走。
// 删字、换行、组字中不落新的；长按空格、连打标点时至少隔 PAW_MIN_GAP_MS 才落一个。每个爪印只有一个元素，日夜都看得见。
// 打得快、词很短（「a 」「I 」、一两个字的上屏、「cat, 」里逗号和空格各算一次）时，新爪印离同一行上还在的爪印
// 不到 PAW_MIN_SPACING_PX 就不落（这一步留给下一个词）：猫不会在同一个地方踩两下，脚印也不叠在一起。
// 连着打英文字母、数字时一直算同一个词，等不到词尾：手停下 PAW_PAUSE_MS 没再打，就在光标前面落一只，
// 像猫走一走、停一下。停下之前光标挪了、换了行、删了字、开始组字或发出去了，这一只就不落。
export const PAW_MIN_GAP_MS = 160;
export const PAW_MIN_SPACING_PX = 14;
export const PAW_PAUSE_MS = 260;
// 爪印的基准点在行的下沿再往下 PAW_DROP_PX：整只落在字脚下面，不压字（字的底边大约在行下沿往上四五像素，
// 爪印 13px，PAW_STEPS 里偏上的那一步顶上也要在这下面）。
const PAW_DROP_PX = 4;
// 一轮里的每一步：相对基准点往右（dx）、往下（dy）挪多少 px，歪多少度（负的是爪尖往上偏）。要调走路的样子只改这几个数：
// PAW_STRIDE_PX 是前后错多少（拉大了左边那两步会偏到上一个字底下），PAW_GAIT_UP_PX / PAW_GAIT_DOWN_PX 是两只脚上下分开多少
// （上面那只再往上会压到字），PAW_TOE_OUT_DEG 是外八多少。
const PAW_STRIDE_PX = 1.5;
const PAW_GAIT_UP_PX = 1.5;
const PAW_GAIT_DOWN_PX = 2.5;
const PAW_TOE_OUT_DEG = 8;
export const PAW_STEPS = [
  { name: 'upper-right', dx: PAW_STRIDE_PX, dy: -PAW_GAIT_UP_PX, tilt: -PAW_TOE_OUT_DEG },
  { name: 'lower-left', dx: -PAW_STRIDE_PX, dy: PAW_GAIT_DOWN_PX, tilt: PAW_TOE_OUT_DEG },
  { name: 'upper-left', dx: -PAW_STRIDE_PX, dy: -PAW_GAIT_UP_PX, tilt: -PAW_TOE_OUT_DEG },
  { name: 'lower-right', dx: PAW_STRIDE_PX, dy: PAW_GAIT_DOWN_PX, tilt: PAW_TOE_OUT_DEG },
] as const;
// 基准点的横坐标见 gapCenter（词后空隙的正下方）。
// 停了这么久再打，或换了一行，从第一步（右上）重新迈起。
const PAW_RESTART_MS = 1500;

interface PawPrint {
  element: HTMLElement;
  textarea: HTMLTextAreaElement;
  /** 落在第几个字符后面（落下时光标的位置）。 */
  position: number;
  /** 爪印中心的横坐标、所在那一行的上沿（判断离得近不近）。 */
  x: number;
  lineTop: number;
  /** 它上面那个字（空白不算）是第几个字符、落下时在哪：字挪了地方，爪印就不该留在原地。 */
  anchor: number;
  anchorX: number;
}

export function createPawEffect(canPlay: () => boolean = () => true): TypingEffectInstance {
  let lastAt = -Infinity;
  let step = 0;
  let lastLineTop: number | null = null;
  let prints: PawPrint[] = [];
  // 上次看的时候字排成什么样（整块字的上沿、光标在哪一行）：没变就不用逐个去量。
  let layout = '';

  const live = () => {
    prints = prints.filter((print) => print.element.isConnected);
    return prints;
  };

  let pauseTimer: ReturnType<typeof setTimeout> | null = null;

  const lift = (print: PawPrint) => {
    const { element } = print;
    if (element.classList.contains(TYPING_EFFECT_LEAVING_CLASS)) return;
    // 从它现在的样子抬起来：已经快淡没了的不会先闪回全亮，刚要落下的也不会先跳出来。
    const { opacity, transform } = getComputedStyle(element);
    if (opacity) element.style.setProperty('--fx-from-o', opacity);
    if (transform && transform !== 'none') element.style.setProperty('--fx-from-t', transform);
    fadeOutItem(element);
  };

  // 折行、滚动把字挪走了：落在旧位置上的爪印抬走，不挂到别的字底下，也不挡着新的落。
  const liftMoved = (textarea: HTMLTextAreaElement) => {
    const landed = live().filter((print) => (
      print.textarea === textarea && !print.element.classList.contains(TYPING_EFFECT_LEAVING_CLASS)
    ));
    if (landed.length === 0) {
      layout = '';
      return;
    }
    const caret = getCaretBox(textarea, textarea.selectionEnd ?? textarea.value.length);
    const top = inputBox(textarea).top - textarea.scrollTop;
    const next = `${Math.round(top)}|${caret ? Math.round(caret.top) : ''}`;
    const changed = next !== layout;
    layout = next;
    if (!changed) return;
    landed.forEach((print) => {
      const now = getCaretBox(textarea, print.anchor);
      if (!now || Math.abs(now.top - print.lineTop) >= 1 || Math.abs(now.x - print.anchorX) >= 1) lift(print);
    });
  };

  // 第 position 个字往后的字没了、换掉了或被挤走了：落在它们底下的爪印抬走。
  const liftAfter = (textarea: HTMLTextAreaElement, position: number) => {
    live().forEach((print) => {
      if (print.textarea === textarea && print.position > position) lift(print);
    });
  };

  const cancelPause = () => {
    if (pauseTimer !== null) clearTimeout(pauseTimer);
    pauseTimer = null;
  };

  const drop = (textarea: HTMLTextAreaElement, text: string | undefined) => {
    const now = Date.now();
    if (now - lastAt < PAW_MIN_GAP_MS) return;
    const position = textarea.selectionEnd ?? textarea.value.length;
    const caret = getVisibleCaretBox(textarea, position);
    if (!caret) return;
    if (now - lastAt >= PAW_RESTART_MS || lastLineTop === null || Math.abs(lastLineTop - caret.top) >= 1) {
      step = 0;
    }
    const { dx, dy, tilt } = PAW_STEPS[step];
    const x = gapCenter(textarea, position, caret, text) + dx;
    // 离同一行上还没抬走的爪印太近：这次不落，也不换步。
    const crowded = live().some((print) => (
      print.textarea === textarea
      && Math.abs(print.lineTop - caret.top) < 1
      && Math.abs(print.x - x) < PAW_MIN_SPACING_PX
      && !print.element.classList.contains(TYPING_EFFECT_LEAVING_CLASS)
    ));
    if (crowded) return;
    lastAt = now;
    lastLineTop = caret.top;
    const element = placeItem(
      textarea.ownerDocument,
      'paw',
      x,
      caret.top + caret.lineHeight + PAW_DROP_PX + dy,
      {
        // 每一脚都差一点点：歪的角度、大小不会印出来一模一样。
        '--fx-tilt': `${(tilt + (Math.random() - 0.5) * 6).toFixed(1)}deg`,
        '--fx-z': (0.94 + Math.random() * 0.12).toFixed(2),
      },
    );
    // 层满了没落下去：下一个还落这一步。
    if (!element) return;
    // 脚底下那一小片：晴窗是洇开的粉，星辉是照亮的一片金光。
    const ground = textarea.ownerDocument.createElement('i');
    ground.className = 'neko-typing-paw__ground';
    element.prepend(ground);
    step = (step + 1) % PAW_STEPS.length;
    const anchor = Math.max(0, textarea.value.slice(0, position).trimEnd().length - 1);
    const above = getCaretBox(textarea, anchor);
    live().push({ element, textarea, position, x, lineTop: caret.top, anchor, anchorX: above?.x ?? caret.x });
  };

  return {
    onInsert: (textarea, insert) => {
      cancelPause();
      const caretAt = textarea.selectionEnd ?? textarea.value.length;
      // 插在中间、或选中一段直接打字换掉：这次插入的起点往后的都不在原处了。
      liftAfter(textarea, caretAt - insert.length);
      liftMoved(textarea);
      // 同一帧里打完字（或词尾的空格）又换了行：光标在空行上，不落。
      if (textarea.value[caretAt - 1] === '\n') return;
      if (insert.wordEnd) {
        drop(textarea, insert.text);
        return;
      }
      // 光标前面是空白：没有字可落。
      if (/\s/u.test(textarea.value[caretAt - 1] ?? '')) return;
      // 还在词中间（字母、数字）：等手停下来再落。
      const armedValue = textarea.value;
      const armedPosition = textarea.selectionEnd;
      pauseTimer = setTimeout(() => {
        pauseTimer = null;
        if (!textarea.isConnected || textarea.value !== armedValue || textarea.selectionEnd !== armedPosition) return;
        if (!canPlay()) return;
        drop(textarea, '');
      }, PAW_PAUSE_MS);
    },
    onCompositionStart: cancelPause,
    onDelete: (textarea) => {
      cancelPause();
      // 落在光标后面的爪印，它脚下的字已经没了（或被挪走了）：抬起来。
      liftAfter(textarea, textarea.selectionEnd ?? textarea.value.length);
      liftMoved(textarea);
      lastLineTop = null;
    },
    onScroll: liftMoved,
    onShift: (textarea, dx, dy) => {
      live().forEach((print) => {
        if (print.textarea !== textarea) return;
        print.x += dx;
        print.anchorX += dx;
        print.lineTop += dy;
      });
      if (lastLineTop !== null) lastLineTop += dy;
    },
    onSend: () => {
      cancelPause();
      live().forEach(lift);
      prints = [];
      lastLineTop = null;
    },
    dispose: () => {
      cancelPause();
      lastAt = -Infinity;
      step = 0;
      lastLineTop = null;
      prints = [];
    },
  };
}

// ── 音符 ─────────────────────────────────────────────────────────
// 只有画面、不出声：每输入一次，光标上方飘起一个音符，左右轻轻晃着淡掉。
// 哪种音符（NOTE_GLYPHS 里的十一种）、飘多高、晃多远都是随机的；相邻两个不会是同一种，看着是在「换音」。
// 一次进来很多字（输入法上屏一句、粘贴）也只飘一个：一下子冒一串反而乱。打完一句也不另外加。
// 晴窗：蓝到粉的音符慢慢漫上去；星辉：金色的音符一下点亮（过曝）再飘起、余辉收掉。
// 连着很快地打时至少隔 NOTES_MIN_GAP_MS 才飘一个，前后两个一左一右地晃开，不挤成一团。组字中、删字、换行不飘。
// 写到第二行往后，音符从第一行字的上面飘起来（横向还是跟着光标），不从上一行的字上穿过去。
export const NOTES_MIN_GAP_MS = 180;
// 音符的种类：和 styles/typing-effect.css 里的 --fx-note-<名字> 一一对应（四分、八分、十六分、附点八分、二分、全音符，
// 连着的两个八分、两个十六分，升号、降号、高音谱号）。
export const NOTE_GLYPHS = [
  'quarter', 'eighth', 'sixteenth', 'dotted', 'half', 'whole', 'beamed', 'beamed16', 'sharp', 'flat', 'clef',
] as const;
export type NoteGlyph = typeof NOTE_GLYPHS[number];
// 音符飘多高（px）、往左右晃多远（px）。
const NOTES_RISE_MIN_PX = 16;
const NOTES_RISE_MAX_PX = 30;
const NOTES_SWAY_MIN_PX = 3;
const NOTES_SWAY_MAX_PX = 9;

export function createNotesEffect(): TypingEffectInstance {
  let lastAt = -Infinity;
  let lastGlyph: NoteGlyph | null = null;
  let target: HTMLTextAreaElement | null = null;
  // 这一个往哪边晃：一左一右轮着来，第一个随机。
  let side = Math.random() < 0.5 ? -1 : 1;

  // 随机挑一种，和上一个不同。
  const pickGlyph = (): NoteGlyph => {
    const choices = NOTE_GLYPHS.filter((glyph) => glyph !== lastGlyph);
    const glyph = choices[Math.min(choices.length - 1, Math.floor(Math.random() * choices.length))];
    lastGlyph = glyph;
    return glyph;
  };

  return {
    onInsert: (textarea) => {
      const now = Date.now();
      if (now - lastAt < NOTES_MIN_GAP_MS) return;
      const caret = getVisibleCaretBox(textarea, textarea.selectionEnd ?? textarea.value.length);
      if (!caret) return;
      lastAt = now;
      target = textarea;
      const rise = NOTES_RISE_MIN_PX + Math.random() * (NOTES_RISE_MAX_PX - NOTES_RISE_MIN_PX);
      const sway = side * (NOTES_SWAY_MIN_PX + Math.random() * (NOTES_SWAY_MAX_PX - NOTES_SWAY_MIN_PX));
      side = -side;
      const depth = Math.random();
      const top = hasLineAbove(textarea, caret) ? getTextTop(textarea) : caret.top;
      placeItem(textarea.ownerDocument, 'note', caret.x + 4, top + 2, {
        '--fx-glyph': `var(--fx-note-${pickGlyph()})`,
        '--fx-rise': `${rise.toFixed(1)}px`,
        '--fx-dx': `${sway.toFixed(1)}px`,
        // 有近有远：近的大、实、飘得慢，远的小、淡、飘得快一点。
        '--fx-z': depth.toFixed(2),
        '--fx-t': `${Math.round(1050 + depth * 350 + Math.random() * 150)}ms`,
        '--fx-lean': `${(side * (5 + Math.random() * 9)).toFixed(1)}deg`,
      });
    },
    // 发送后音符照常飘完；聊天条收起来了才快进收掉。
    onFold: () => {
      if (target) hurryItems(target.ownerDocument, ['note']);
    },
    dispose: () => {
      lastAt = -Infinity;
      lastGlyph = null;
      target = null;
    },
  };
}

// canPlay：到点了才放的（停顿后迸开、停顿后落爪）放之前再问一次，这期间可能已经关掉了。
const EFFECTS: Record<TypingEffectStyle, (canPlay?: () => boolean) => TypingEffectInstance> = {
  'glow-line': createGlowLineEffect,
  starburst: createStarburstEffect,
  combo: createComboEffect,
  paw: createPawEffect,
  notes: createNotesEffect,
};

export function createTypingEffect(style: TypingEffectStyle, canPlay?: () => boolean): TypingEffectInstance {
  return EFFECTS[style](canPlay);
}

/** 聊天栏发出了一条消息：告诉挂在 root 上的打字特效（连击拿它来结算）。 */
export function notifyTypingEffectSend(root: HTMLElement | null): void {
  root?.dispatchEvent(new Event(TYPING_EFFECT_SEND_EVENT));
}

// 上屏之后多久以内来的同样内容，算浏览器补报的（人来不及在这么短的时间里选中再打一遍）。
const COMMIT_ECHO_MS = 80;

/**
 * 给 rootRef 下的聊天输入框（textarea.composer-input）挂上打字特效。
 * 只在设置打开、且系统未要求减少动态效果时出现；输入法组字过程中不放，上屏时放一次。换行不放；删除不放新特效（星芒里挂着的星会跟着退）。
 */
export function useTypingEffect(rootRef: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return undefined;
    const reducedMotion = typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-reduced-motion: reduce)')
      : null;
    type Pending =
      | { kind: 'insert'; textarea: HTMLTextAreaElement; insert: TypingInsert; end: number }
      | { kind: 'send' }
      | { kind: 'call'; run: (fx: TypingEffectInstance) => void };
    let queue: Pending[] = [];
    let frame: number | null = null;
    let enabled = readTypingEffectEnabled();
    let style = readTypingEffectStyle();

    const targetInput = (target: EventTarget | null): HTMLTextAreaElement | null => (
      target instanceof HTMLTextAreaElement && target.matches(INPUT_SELECTOR) ? target : null
    );
    // 收掉现在这一个、重新来过。还没放的也不要了：那是打给旧样式的，不能算到新样式头上。
    const restart = () => {
      queue = [];
      effect.dispose();
      effect = createEffect();
    };
    const refresh = () => {
      enabled = readTypingEffectEnabled();
      const nextStyle = readTypingEffectStyle();
      if (nextStyle === style && enabled) return;
      style = nextStyle;
      restart();
    };
    // 事件是为了关掉、换样式时及时收掉常驻的星；放特效前再对一次当前值兜底（万一哪条同步路没发事件）。
    function canPlay(): boolean {
      if (enabled !== readTypingEffectEnabled() || style !== readTypingEffectStyle()) refresh();
      return enabled && !reducedMotion?.matches;
    }
    // 到点才放的那些先问一句：问的时候才发现换了样式，这一个就已经被换下来了，不再放。
    const createEffect = (): TypingEffectInstance => {
      const created: TypingEffectInstance = createTypingEffect(style, () => {
        if (!canPlay() || effect !== created) return false;
        // 这就要放了。先让挂着的跟到现在的位置：不然新放的量的是新位置，下一帧又跟着旧的多挪一次。
        follow();
        // 等着的时候屏幕上可能空过，那时已经不看输入框在哪了，重新看起来。
        startWatch();
        return true;
      });
      return created;
    };
    let effect = createEffect();
    // 正放着的时候打开了「减少动态效果」：挂着的、等着的一起收掉。
    const handleMotionPreference = () => {
      if (reducedMotion?.matches) restart();
    };
    // 特效钉在屏幕上，输入框却可能被别的东西整个顶开（完整聊天窗里弹出回复选项、小窗被拖走）：没有事件会说这件事。
    // 所以还有特效挂着的时候每一帧看一眼输入框在哪，挪了就让它们跟着平移；都播完了就不看了。
    let lastInput: HTMLTextAreaElement | null = null;
    let anchor: { textarea: HTMLTextAreaElement; box: Box } | null = null;
    let watchFrame: number | null = null;
    // typed：这一帧里有新打的字。
    const follow = (typed = false) => {
      if (!anchor) return;
      const { textarea, box } = anchor;
      const now = inputBox(textarea);
      anchor.box = now;
      const resized = Math.abs(now.width - box.width) >= 0.5 || Math.abs(now.height - box.height) >= 0.5;
      // 打字折行，各样式放新的时候自己会处理；收成毛线球、输入框没了的，不跟过去。
      if (resized && (typed || now.width <= 0 || now.height <= 0 || textarea.closest('[inert]'))) return;
      const dx = now.left - box.left;
      const dy = now.top - box.top;
      if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) {
        // 还没算进去的零头留着，慢慢挪的也不会漏掉。
        anchor.box = { ...now, left: box.left, top: box.top };
      } else {
        shiftItems(textarea.ownerDocument, dx, dy);
        effect.onShift?.(textarea, dx, dy);
      }
      // 宽窄变了字可能重新折行：和滚动一样，字不在原处的收掉。
      if (resized) effect.onScroll?.(textarea);
    };
    const watch = () => {
      watchFrame = null;
      if (!anchor?.textarea.ownerDocument.querySelector(`.${TYPING_EFFECT_LAYER_CLASS}`)?.childElementCount) {
        anchor = null;
        return;
      }
      // 这一帧还有要放的：等 flush 去对，它知道是不是打字撑高的。
      if (frame === null) follow();
      watchFrame = window.requestAnimationFrame(watch);
    };
    function startWatch() {
      if (!lastInput) return;
      if (anchor?.textarea !== lastInput) anchor = { textarea: lastInput, box: inputBox(lastInput) };
      if (watchFrame === null) watchFrame = window.requestAnimationFrame(watch);
    }

    // 特效等到下一帧再放：这一下输入框可能要变高、滚动（React 在事件之后才重新排版），
    // 等它排好再量光标，特效才落在字上，不会先出现在旧位置。按事件的先后依次放。
    // 同一帧里连着的几次插入并成一次：到下一帧时光标已经在最后，分开放的话每次都量在同一个位置上。
    const flush = () => {
      frame = null;
      // 先问再取：这时才发现换了样式的话，队列会被清空，打给旧样式的不会算到新样式头上。
      const playable = canPlay();
      const pending = queue;
      queue = [];
      if (!playable) return;
      // 先让已经挂着的跟到现在的位置，再接着画：不然会当成换了行，光断掉、爪印抬走。
      follow(pending.some((item) => item.kind === 'insert'));
      pending.forEach((item) => {
        if (item.kind === 'insert') {
          effect.onInsert(item.textarea, item.insert);
          lastInput = item.textarea;
          startWatch();
        } else if (item.kind === 'send') effect.onSend?.();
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
    const deferInsert = (textarea: HTMLTextAreaElement, insert: TypingInsert, start: number, end: number) => {
      const last = queue[queue.length - 1];
      if (last?.kind === 'insert' && last.textarea === textarea) {
        const strokes = [...(last.insert.strokes ?? [last.insert]), insert];
        // 首尾接着的才连成一段画；光标在这一帧里跳到了别处，就只画现在光标这里的，前面那次只计分。
        last.insert = last.end !== start ? { ...insert, strokes } : {
          length: last.insert.length + insert.length,
          wordEnd: last.insert.wordEnd || insert.wordEnd,
          sentenceEnd: last.insert.sentenceEnd || insert.sentenceEnd,
          // 并起来的几次都是输入法上屏才算上屏（混进了粘贴、按键就不算）。
          committed: Boolean(last.insert.committed && insert.committed),
          text: (last.insert.text ?? '') + (insert.text ?? ''),
          strokes,
        };
        last.end = end;
      } else {
        queue.push({ kind: 'insert', textarea, insert, end });
      }
      schedule();
    };
    const play = (textarea: HTMLTextAreaElement, data: string, committed: boolean) => {
      // 插入前光标左边是什么，要在事件当下就取（下一帧之前可能又打了字）。
      const end = textarea.selectionEnd ?? textarea.value.length;
      const start = Math.max(0, end - data.length);
      const before = textarea.value.slice(0, start);
      const insert: TypingInsert = {
        length: Math.max(1, data.length),
        wordEnd: isWordEndInsert(data, committed),
        sentenceEnd: isSentenceEndInsert(data, before),
        committed,
        text: data,
      };
      deferInsert(textarea, insert, start, end);
    };

    // 刚上屏的那一次（见 handleInput）。
    let committed: { textarea: HTMLTextAreaElement; data: string; value: string; at: number } | null = null;

    const handleInput = (event: Event) => {
      const textarea = targetInput(event.target);
      if (!textarea) return;
      const inputEvent = event as InputEvent;
      const inputType = inputEvent.inputType || '';
      // macOS 的 WebKit 上屏时另外报「删掉组字文本」「插入上屏文本」，和 compositionend 是同一件事，只认后者。
      if (inputType === 'deleteCompositionText' || inputType === 'insertFromComposition') return;
      // 也有上屏之后马上再补一次普通插入的：输入框里的字和上屏那一刻一模一样，说明这次什么也没多打，不算。
      // 过了一会儿才来的不是补的：是选中刚上屏的字、又打了一样的。
      const last = committed;
      committed = null;
      if (last && inputType === 'insertText' && Date.now() - last.at < COMMIT_ECHO_MS
        && last.textarea === textarea && last.value === textarea.value
        && (!inputEvent.data || inputEvent.data === last.data)) return;
      if (!canPlay()) return;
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
      committed = null;
      // 停顿的计时当场就停，不等下一帧（等的时候可能正好到点）；下一帧再停一次，管住同一帧里前面那几下重新起的计时。
      effect.onCompositionStart?.();
      defer((fx) => fx.onCompositionStart?.());
    };
    const handleCompositionUpdate = (event: CompositionEvent) => {
      const textarea = targetInput(event.target);
      if (!textarea) return;
      defer((fx) => fx.onCompositionUpdate?.(textarea));
    };
    const handleCompositionEnd = (event: CompositionEvent) => {
      const textarea = targetInput(event.target);
      if (!textarea) return;
      if (!event.data) {
        defer((fx) => fx.onCompositionCancel?.());
        return;
      }
      committed = { textarea, data: event.data, value: textarea.value, at: Date.now() };
      if (!canPlay()) return;
      play(textarea, event.data, true);
    };

    // 只管用户自己滚的：打字带着滚的，那一下插入和它在同一帧里，量到的已经是滚完的位置，这里不会多收。
    const handleScroll = (event: Event) => {
      const textarea = targetInput(event.target);
      if (textarea && canPlay()) defer((fx) => fx.onScroll?.(textarea));
    };

    // 聊天条往毛线球里收的那 1 秒左右输入框还在，外层一开始收就标上 inert。
    const handleFold = () => {
      if (!root.querySelector(INPUT_SELECTOR)?.closest('[inert]')) return;
      // 这一帧里刚发出去的先结算完，再收。
      if (queue.some((item) => item.kind === 'send')) {
        if (frame !== null) window.cancelAnimationFrame(frame);
        flush();
      }
      queue = [];
      if (effect.onFold) effect.onFold();
      else effect.onSend?.();
    };
    const foldObserver = typeof MutationObserver === 'function' ? new MutationObserver(handleFold) : null;
    foldObserver?.observe(root, { attributes: true, attributeFilter: ['inert'], subtree: true });

    const handleSend = () => {
      effect.onSendStart?.();
      queue.push({ kind: 'send' });
      schedule();
    };

    root.addEventListener('input', handleInput);
    root.addEventListener('compositionstart', handleCompositionStart);
    root.addEventListener('compositionupdate', handleCompositionUpdate);
    root.addEventListener('compositionend', handleCompositionEnd);
    root.addEventListener(TYPING_EFFECT_SEND_EVENT, handleSend);
    // scroll 不冒泡，用捕获。
    root.addEventListener('scroll', handleScroll, { capture: true, passive: true });
    reducedMotion?.addEventListener?.('change', handleMotionPreference);
    window.addEventListener(TYPING_EFFECT_CHANGED_EVENT, refresh);
    return () => {
      root.removeEventListener('input', handleInput);
      root.removeEventListener('compositionstart', handleCompositionStart);
      root.removeEventListener('compositionupdate', handleCompositionUpdate);
      root.removeEventListener('compositionend', handleCompositionEnd);
      root.removeEventListener(TYPING_EFFECT_SEND_EVENT, handleSend);
      root.removeEventListener('scroll', handleScroll, { capture: true });
      reducedMotion?.removeEventListener?.('change', handleMotionPreference);
      window.removeEventListener(TYPING_EFFECT_CHANGED_EVENT, refresh);
      foldObserver?.disconnect();
      if (frame !== null) window.cancelAnimationFrame(frame);
      if (watchFrame !== null) window.cancelAnimationFrame(watchFrame);
      queue = [];
      effect.dispose();
    };
  }, [rootRef]);
}
