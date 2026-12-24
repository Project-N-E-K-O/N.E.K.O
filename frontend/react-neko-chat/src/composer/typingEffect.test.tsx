import { act, render } from '@testing-library/react';
import { useRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  COMBO_CRIT_MAX_HITS,
  COMBO_CRIT_MIN_CHARS,
  COMBO_GRADES,
  COMBO_SHOW_AT,
  COMBO_TIMEOUT_MS,
  DEFAULT_TYPING_EFFECT_STYLE,
  GLOW_TIP_MIN_GAP_MS,
  GLOW_TRAIL_IDLE_MS,
  GLOW_TRAIL_MAX_PX,
  NOTES_MIN_GAP_MS,
  NOTE_GLYPHS,
  PAW_MIN_GAP_MS,
  PAW_MIN_SPACING_PX,
  PAW_PAUSE_MS,
  PAW_STEPS,
  STARBURST_IDLE_MS,
  TYPING_EFFECT_CHANGED_EVENT,
  TYPING_EFFECT_ITEM_CLASS,
  TYPING_EFFECT_LAYER_CLASS,
  TYPING_EFFECT_LEAVING_CLASS,
  TYPING_EFFECT_ENABLED_SETTING,
  TYPING_EFFECT_MAX_ITEMS,
  TYPING_EFFECT_STYLE_SETTING,
  comboTier,
  createComboEffect,
  createGlowLineEffect,
  createNotesEffect,
  createPawEffect,
  createStarburstEffect,
  endsSentence,
  findSentenceStart,
  hasLineAbove,
  isSentenceEndInsert,
  isWordEndInsert,
  notifyTypingEffectSend,
  readTypingEffectEnabled,
  readTypingEffectStyle,
  useTypingEffect,
} from './typingEffect';
import stylesCss from '../styles.css?inline';

function Harness() {
  const ref = useRef<HTMLElement | null>(null);
  useTypingEffect(ref);
  return (
    <section ref={ref}>
      <textarea className="composer-input" data-testid="input" />
      <textarea className="other-input" data-testid="other" />
    </section>
  );
}

// jsdom 不做布局：给输入框一个非零尺寸，特效才有落点。
function giveSize(element: HTMLElement) {
  element.getBoundingClientRect = () => ({
    x: 10, y: 20, left: 10, top: 20, right: 210, bottom: 60, width: 200, height: 40, toJSON: () => ({}),
  });
}

// 特效在下一帧才放（等输入框排好版）。测试里手动推帧：fire 派发事件后把这一帧放掉。
let frames: FrameRequestCallback[] = [];
function flushFrames() {
  const pending = frames;
  frames = [];
  pending.forEach((callback) => callback(0));
}

// jsdom 不排版，光标永远量在最左边。测量用的标记 span 前面有几个字，就当它往右 8px 一个字。
const CHAR_PX = 8;

beforeEach(() => {
  Object.defineProperty(HTMLSpanElement.prototype, 'offsetLeft', {
    configurable: true,
    get(this: HTMLSpanElement) {
      return (this.previousSibling?.textContent?.length ?? 0) * CHAR_PX;
    },
  });
  frames = [];
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => frames.push(callback));
  vi.stubGlobal('cancelAnimationFrame', () => {
    frames = [];
  });
});

// 假计时器不接管 requestAnimationFrame：帧还是由上面的 flushFrames 手动推。
function useFakeTimers() {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
}

function fire(element: HTMLElement, event: Event) {
  element.dispatchEvent(event);
  flushFrames();
}

function typeInto(element: HTMLElement, inputType: string, data: string | null = 'a', isComposing = false) {
  fire(element, new InputEvent('input', { bubbles: true, inputType, data, isComposing }));
}

const count = (variant: string) => document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}--${variant}`).length;
// 还亮着的那道字光（不算正在收的）。
const liveTrails = () => document.querySelectorAll<HTMLElement>(
  `.${TYPING_EFFECT_ITEM_CLASS}--trail:not(.${TYPING_EFFECT_LEAVING_CLASS})`,
);
const px = (element: Element | undefined, name: string) => parseFloat((element as HTMLElement | undefined)?.style.getPropertyValue(name) ?? '');

// 把特效层塞满（和上限一样多的元素）。
function fillLayer() {
  const layer = document.createElement('div');
  layer.className = TYPING_EFFECT_LAYER_CLASS;
  for (let i = 0; i < TYPING_EFFECT_MAX_ITEMS; i += 1) {
    const item = document.createElement('span');
    item.className = TYPING_EFFECT_ITEM_CLASS;
    layer.appendChild(item);
  }
  document.body.appendChild(layer);
}

// 宿主页里这两项是 app-state.js 挂在 window 上的对话设置全局；测试里直接写。
const settings = window as unknown as Record<string, unknown>;

function setSetting(key: string, value: unknown) {
  settings[key] = value;
}

function setEnabled(enabled: boolean) {
  setSetting(TYPING_EFFECT_ENABLED_SETTING, enabled);
  window.dispatchEvent(new CustomEvent(TYPING_EFFECT_CHANGED_EVENT));
}

afterEach(() => {
  // 用例中途失败时，假计时器也不能带到下一个用例里。
  vi.useRealTimers();
  delete (HTMLSpanElement.prototype as unknown as Record<string, unknown>).offsetLeft;
  vi.unstubAllGlobals();
  delete settings[TYPING_EFFECT_ENABLED_SETTING];
  delete settings[TYPING_EFFECT_STYLE_SETTING];
  document.querySelectorAll(`.${TYPING_EFFECT_LAYER_CLASS}`).forEach((node) => node.remove());
  document.documentElement.removeAttribute('data-theme');
});

describe('typing effect settings', () => {
  it('is off unless explicitly enabled', () => {
    expect(readTypingEffectEnabled()).toBe(false);
    setSetting(TYPING_EFFECT_ENABLED_SETTING, 'true');
    expect(readTypingEffectEnabled()).toBe(false);
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    expect(readTypingEffectEnabled()).toBe(true);
  });

  it('falls back to the default style for missing or unknown values', () => {
    expect(readTypingEffectStyle()).toBe(DEFAULT_TYPING_EFFECT_STYLE);
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'sparkle-rain');
    expect(readTypingEffectStyle()).toBe(DEFAULT_TYPING_EFFECT_STYLE);
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'starburst');
    expect(readTypingEffectStyle()).toBe('starburst');
  });
});

describe('typing effect in the chat input', () => {
  it('draws a glow line only while enabled, and follows the setting live', () => {
    const { getByTestId } = render(<Harness />);
    const input = getByTestId('input');
    giveSize(input);

    typeInto(input, 'insertText');
    expect(count('trail')).toBe(0);

    act(() => setEnabled(true));
    typeInto(input, 'insertText');
    expect(liveTrails()).toHaveLength(1);

    act(() => setEnabled(false));
    expect(count('trail')).toBe(0);
    typeInto(input, 'insertText');
    expect(count('trail')).toBe(0);
  });

  it('picks up a setting changed without an event before drawing', () => {
    const { getByTestId } = render(<Harness />);
    const input = getByTestId('input');
    giveSize(input);
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    typeInto(input, 'insertText');
    expect(count('trail')).toBe(1);
  });

  it('adds a star at the end of a word or an IME commit, not after every letter', () => {
    useFakeTimers();
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    const { getByTestId } = render(<Harness />);
    const input = getByTestId('input');
    giveSize(input);
    const pause = () => vi.advanceTimersByTime(GLOW_TIP_MIN_GAP_MS);

    typeInto(input, 'insertText', 'a');
    expect(count('tip')).toBe(0);
    typeInto(input, 'insertText', ' ');
    expect(count('tip')).toBe(1);
    pause();
    typeInto(input, 'insertText', '，');
    expect(count('tip')).toBe(2);
    pause();

    fire(input, new CompositionEvent('compositionend', { bubbles: true, data: '你好' }));
    expect(count('tip')).toBe(3);
    vi.useRealTimers();
  });

  it('does not stack word stars when space is held down', () => {
    useFakeTimers();
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    const { getByTestId } = render(<Harness />);
    const input = getByTestId('input');
    giveSize(input);
    // 长按空格：按键自动重复，约 30ms 一下。
    for (let i = 0; i < 10; i += 1) {
      typeInto(input, 'insertText', ' ');
      vi.advanceTimersByTime(30);
    }
    expect(count('tip')).toBe(2);
    vi.useRealTimers();
  });

  it('waits for the next frame and measures the input as laid out then', () => {
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    const { getByTestId } = render(<Harness />);
    const input = getByTestId('input');
    giveSize(input);
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: 'a' }));
    expect(count('trail')).toBe(0);
    // 事件之后输入框挪了位置（例如变高后往上长）：特效要落在新位置。
    input.getBoundingClientRect = () => ({
      x: 10, y: 120, left: 10, top: 120, right: 210, bottom: 160, width: 200, height: 40, toJSON: () => ({}),
    });
    flushFrames();
    expect(px(liveTrails()[0], '--fx-y')).toBeGreaterThan(120);
  });

  it('draws nothing while the caret line is scrolled out of view', () => {
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    const { getByTestId } = render(<Harness />);
    const input = getByTestId('input');
    giveSize(input);
    Object.defineProperty(input, 'scrollTop', { configurable: true, value: 200 });
    typeInto(input, 'insertText', ' ');
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}`)).toBeNull();
  });

  it('skips IME composition, deletions, line breaks and other inputs', () => {
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    const { getByTestId } = render(<Harness />);
    const input = getByTestId('input');
    const other = getByTestId('other');
    giveSize(input);
    giveSize(other);

    typeInto(input, 'insertCompositionText', 'n', true);
    typeInto(input, 'deleteContentBackward', null);
    typeInto(input, 'insertLineBreak', null);
    typeInto(other, 'insertText');
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}`)).toBeNull();
  });
});

describe('starburst', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  function setup() {
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'starburst');
    const utils = render(<Harness />);
    const input = utils.getByTestId('input') as HTMLTextAreaElement;
    giveSize(input);
    const typeChar = (ch: string) => {
      input.value += ch;
      input.selectionStart = input.selectionEnd = input.value.length;
      typeInto(input, 'insertText', ch);
    };
    const deleteChar = () => {
      input.value = input.value.slice(0, -1);
      input.selectionStart = input.selectionEnd = input.value.length;
      typeInto(input, 'deleteContentBackward', null);
    };
    return { ...utils, input, typeChar, deleteChar };
  }

  // 挂着的那颗星（不算正在淡出的）。
  const charge = () => document.querySelector<HTMLElement>(
    `.${TYPING_EFFECT_ITEM_CLASS}--charge:not(.${TYPING_EFFECT_LEAVING_CLASS})`,
  );
  const level = () => Number(charge()?.style.getPropertyValue('--fx-c'));
  const leaving = () => document.querySelectorAll(`.${TYPING_EFFECT_LEAVING_CLASS}`).length;

  it('builds up one star while typing instead of a star per letter', () => {
    useFakeTimers();
    const { typeChar } = setup();
    typeChar('a');
    const first = Number(charge()?.style.getPropertyValue('--fx-c'));
    typeChar('b');
    typeChar('c');
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}--charge`)).toHaveLength(1);
    expect(Number(charge()?.style.getPropertyValue('--fx-c'))).toBeGreaterThan(first);
    expect(count('burst')).toBe(0);
  });

  it('creates no invisible rays or sparks in the light theme, however often it bursts', () => {
    useFakeTimers();
    const { typeChar } = setup();
    for (let i = 0; i < 12; i += 1) {
      typeChar('好');
      typeChar('。');
    }
    expect(count('rays')).toBe(0);
    expect(count('spark')).toBe(0);
    // 名额没被看不见的占掉：第十二次照样迸开。
    expect(count('burst')).toBe(12);
  });

  it('bursts when typing pauses, and the held star goes away', () => {
    useFakeTimers();
    document.documentElement.setAttribute('data-theme', 'dark');
    const { typeChar } = setup();
    typeChar('a');
    typeChar('b');
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    });
    expect(charge()).toBeNull();
    expect(count('burst')).toBe(1);
    expect(count('spark')).toBeGreaterThan(0);
    expect(count('streak')).toBe(0);
  });

  it('bursts right away with a streak over the sentence when a sentence ends', () => {
    useFakeTimers();
    const { typeChar } = setup();
    typeChar('a');
    typeChar('b');
    typeChar('。');
    expect(count('burst')).toBe(1);
    expect(count('streak')).toBe(1);
    expect(charge()).toBeNull();
  });

  it('quietly drops the held star when the message was sent before the pause', () => {
    useFakeTimers();
    const { input, typeChar } = setup();
    typeChar('a');
    input.value = '';
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    });
    expect(charge()).toBeNull();
    expect(count('burst')).toBe(0);
    // 淡出，不是一下没了；淡完就移走。
    expect(leaving()).toBe(1);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(leaving()).toBe(0);
  });

  it('keeps the charge while an IME composition is being typed', () => {
    useFakeTimers();
    const { input, typeChar } = setup();
    typeChar('a');
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    // 拼一个长词组：组字中一直在按键，前后加起来远超攒力的保留时间。
    for (let i = 0; i < 10; i += 1) {
      act(() => {
        vi.advanceTimersByTime(300);
      });
      fire(input, new CompositionEvent('compositionupdate', { bubbles: true, data: 'nihao'.slice(0, i % 5 + 1) }));
    }
    input.value += '你好';
    input.selectionStart = input.selectionEnd = input.value.length;
    fire(input, new CompositionEvent('compositionend', { bubbles: true, data: '你好' }));
    // 之前攒的 0.1 基本留着，再加上两个字。
    expect(level()).toBeGreaterThan(0.28);
  });

  it('waits for a space before treating a half-width . ! ? as a sentence end', () => {
    useFakeTimers();
    const { typeChar } = setup();
    for (const ch of '3.14 v1.2 ok...') typeChar(ch);
    expect(count('burst')).toBe(0);
    typeChar(' ');
    expect(count('burst')).toBe(1);
    expect(charge()).toBeNull();
  });

  it('follows the caret back on delete and settles without bursting', () => {
    useFakeTimers();
    const { typeChar, deleteChar } = setup();
    typeChar('a');
    typeChar('b');
    typeChar('c');
    const before = level();
    deleteChar();
    expect(level()).toBeLessThan(before);
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    });
    expect(count('burst')).toBe(0);
    expect(charge()).toBeNull();
    expect(leaving()).toBe(1);

    // 删完接着打：最后一下是打字，停下来照常迸开。
    typeChar('d');
    deleteChar();
    typeChar('e');
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    });
    expect(count('burst')).toBe(1);
  });

  it('settles the held star right away when everything is deleted', () => {
    useFakeTimers();
    const { typeChar, deleteChar } = setup();
    typeChar('a');
    typeChar('b');
    deleteChar();
    expect(charge()).not.toBeNull();
    deleteChar();
    expect(charge()).toBeNull();
    expect(leaving()).toBe(1);
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    });
    expect(count('burst')).toBe(0);
  });

  it('removes the held star when the effect is turned off', () => {
    useFakeTimers();
    const { typeChar } = setup();
    typeChar('a');
    expect(charge()).not.toBeNull();
    act(() => setEnabled(false));
    expect(charge()).toBeNull();
  });

  it('does not burst while an IME composition is still open', () => {
    useFakeTimers();
    const { input, typeChar } = setup();
    typeChar('a');
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS * 3);
    });
    expect(count('burst')).toBe(0);
    expect(charge()).not.toBeNull();

    // 上屏后照常重新计时，停顿后迸开。
    input.value += '你好';
    input.selectionStart = input.selectionEnd = input.value.length;
    fire(input, new CompositionEvent('compositionend', { bubbles: true, data: '你好' }));
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    });
    expect(count('burst')).toBe(1);
  });

  it('still settles the held star after a cancelled IME composition', () => {
    useFakeTimers();
    const { input, typeChar } = setup();
    typeChar('a');
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    fire(input, new CompositionEvent('compositionend', { bubbles: true, data: '' }));
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    });
    expect(charge()).toBeNull();
    expect(count('burst')).toBe(1);
  });

  it('keeps the held star within the shared item cap', () => {
    const textarea = document.createElement('textarea');
    document.body.appendChild(textarea);
    giveSize(textarea);
    fillLayer();
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    const effect = createStarburstEffect();
    effect.onInsert(textarea, { length: 1, wordEnd: false, sentenceEnd: false });
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    effect.dispose();
    textarea.remove();
  });

  it('tells sentence ends from dots inside words and numbers', () => {
    expect(isSentenceEndInsert('。', '你好')).toBe(true);
    expect(isSentenceEndInsert('好的～', '')).toBe(true);
    expect(isSentenceEndInsert('.', 'Hello')).toBe(false);
    expect(isSentenceEndInsert(' ', 'Hello.')).toBe(true);
    expect(isSentenceEndInsert(' ', 'He said "hi!"')).toBe(true);
    expect(isSentenceEndInsert(' ', 'Hello')).toBe(false);
    expect(isSentenceEndInsert('4', '3.1')).toBe(false);
    // 句子后面多敲几个空格，不是又打完了一句。
    expect(isSentenceEndInsert(' ', 'Hello. ')).toBe(false);
    expect(endsSentence('Hello.')).toBe(true);
    expect(endsSentence('好。」 ')).toBe(true);
    expect(endsSentence('3.14')).toBe(false);
  });

  it('finds where the current sentence starts', () => {
    expect(findSentenceStart('你好。今天也想聊天。', 10)).toBe(3);
    expect(findSentenceStart('hello world!', 12)).toBe(0);
    expect(findSentenceStart('第一行\n第二行', 7)).toBe(4);
    // 数字、缩写里的点不是上一句的句末。
    expect(findSentenceStart('价格 3.14 元.', 10)).toBe(0);
    expect(findSentenceStart('Hi. It is 3.14.', 15)).toBe(3);
    expect(findSentenceStart('他说"好." 然后走了。', 12)).toBe(5);
  });

  it('copes with a huge run of blanks without stalling', () => {
    const blanks = `${' '.repeat(60000)}x`;
    const startedAt = performance.now();
    expect(endsSentence(blanks)).toBe(false);
    expect(isSentenceEndInsert(' ', blanks)).toBe(false);
    expect(performance.now() - startedAt).toBeLessThan(200);
  });

  it('does not burst again for the extra spaces after a sentence', () => {
    useFakeTimers();
    const { typeChar } = setup();
    for (const ch of 'Hi.   ') typeChar(ch);
    expect(count('burst')).toBe(1);
  });

  it('settles quietly after a delete even when the layer had no room for the star', () => {
    useFakeTimers();
    const { typeChar, deleteChar } = setup();
    fillLayer();
    typeChar('a');
    typeChar('b');
    expect(charge()).toBeNull();
    deleteChar();
    document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).forEach((node) => node.remove());
    vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    expect(count('burst')).toBe(0);
  });

  it('stops the pause timer the moment a composition starts, not a frame later', () => {
    useFakeTimers();
    const { input, typeChar } = setup();
    typeChar('a');
    vi.advanceTimersByTime(STARBURST_IDLE_MS - 5);
    input.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    vi.advanceTimersByTime(20);
    expect(count('burst')).toBe(0);
  });

  it('puts the held star away when its line is scrolled out of view', () => {
    useFakeTimers();
    const { input, typeChar } = setup();
    typeChar('a');
    expect(charge()).not.toBeNull();
    Object.defineProperty(input, 'scrollTop', { configurable: true, value: 200 });
    fire(input, new Event('scroll'));
    expect(charge()).toBeNull();
    expect(leaving()).toBe(1);
  });

  it('puts everything away when reduced motion is switched on while a star is held', () => {
    useFakeTimers();
    const listeners = new Set<() => void>();
    const query = {
      matches: false,
      addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
    };
    vi.stubGlobal('matchMedia', () => query);
    const { typeChar, unmount } = setup();
    typeChar('a');
    query.matches = true;
    listeners.forEach((listener) => listener());
    expect(charge()).toBeNull();
    vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    expect(count('burst')).toBe(0);
    unmount();
    expect(listeners.size).toBe(0);
  });

  it('does not burst after the setting was turned off without an event', () => {
    useFakeTimers();
    const { typeChar } = setup();
    typeChar('a');
    setSetting(TYPING_EFFECT_ENABLED_SETTING, false);
    vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    expect(count('burst')).toBe(0);
  });
});

describe('glow line trail', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  function setup() {
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    const utils = render(<Harness />);
    const input = utils.getByTestId('input') as HTMLTextAreaElement;
    giveSize(input);
    const typeText = (text: string) => {
      for (const ch of text) {
        const at = input.selectionEnd ?? input.value.length;
        input.value = input.value.slice(0, at) + ch + input.value.slice(at);
        input.selectionStart = input.selectionEnd = at + 1;
        typeInto(input, 'insertText', ch);
      }
    };
    const deleteChar = () => {
      const at = input.selectionEnd ?? input.value.length;
      input.value = input.value.slice(0, at - 1) + input.value.slice(at);
      input.selectionStart = input.selectionEnd = at - 1;
      typeInto(input, 'deleteContentBackward', null);
    };
    return { input, typeText, deleteChar };
  }

  it('is one trail that follows the caret, not a piece per letter', () => {
    const { typeText } = setup();
    typeText('he');
    const width = px(liveTrails()[0], '--fx-w');
    typeText('llo');
    expect(count('trail')).toBe(1);
    expect(px(liveTrails()[0], '--fx-w')).toBeGreaterThan(width);
  });

  it('keeps the trail no longer than the cap', () => {
    const { typeText } = setup();
    typeText('abcdefghijklmnopqrstu');
    expect(count('trail')).toBe(1);
    expect(px(liveTrails()[0], '--fx-w')).toBeLessThanOrEqual(GLOW_TRAIL_MAX_PX);
  });

  it('pulls the head back on delete', () => {
    const { typeText, deleteChar } = setup();
    typeText('abcd');
    const width = px(liveTrails()[0], '--fx-w');
    deleteChar();
    expect(liveTrails()).toHaveLength(1);
    expect(px(liveTrails()[0], '--fx-w')).toBeLessThan(width);
  });

  it('fades the trail out after a pause', () => {
    useFakeTimers();
    const { typeText } = setup();
    typeText('ab');
    act(() => {
      vi.advanceTimersByTime(GLOW_TRAIL_IDLE_MS + 10);
    });
    expect(liveTrails()).toHaveLength(0);
    expect(count('trail')).toBe(1);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(count('trail')).toBe(0);
  });

  it('lights the same trail up again when typing resumes while it is fading, instead of butting a new one against it', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    typeText('ab');
    const [trail] = liveTrails();
    act(() => {
      vi.advanceTimersByTime(GLOW_TRAIL_IDLE_MS + 200);
    });
    expect(liveTrails()).toHaveLength(0);
    typeText('c');
    expect(count('trail')).toBe(1);
    expect(liveTrails()[0]).toBe(trail);
    expect(px(trail, '--fx-w')).toBeCloseTo(3 * CHAR_PX, 0);
    // 收的时候定的移除计时不能把续上的这道也带走。
    act(() => {
      vi.advanceTimersByTime(GLOW_TRAIL_IDLE_MS - 10);
    });
    expect(liveTrails()[0]).toBe(trail);
    // 换了地方打：正在收的那道照常收完，另起一道。
    act(() => {
      vi.advanceTimersByTime(100);
    });
    input.selectionStart = input.selectionEnd = 0;
    typeText('x');
    expect(count('trail')).toBe(2);
    expect(liveTrails()[0]).not.toBe(trail);
  });

  it('lights a fading trail up again as soon as an IME composition starts at its head', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    typeText('ab');
    const [trail] = liveTrails();
    act(() => {
      vi.advanceTimersByTime(GLOW_TRAIL_IDLE_MS + 200);
    });
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    // 拼一个词常常比光收完还久。
    act(() => {
      vi.advanceTimersByTime(GLOW_TRAIL_IDLE_MS * 2);
    });
    input.value += '呀';
    input.selectionStart = input.selectionEnd = input.value.length;
    fire(input, new CompositionEvent('compositionend', { bubbles: true, data: '呀' }));
    expect(count('trail')).toBe(1);
    expect(liveTrails()[0]).toBe(trail);
  });

  it('leaves a fading trail alone when a composition starts somewhere else', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    typeText('abcdef');
    act(() => {
      vi.advanceTimersByTime(GLOW_TRAIL_IDLE_MS + 100);
    });
    input.selectionStart = input.selectionEnd = 1;
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    expect(liveTrails()).toHaveLength(0);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(count('trail')).toBe(0);
  });

  it('starts a new trail when typing somewhere else', () => {
    const { input, typeText } = setup();
    typeText('abcdef');
    input.selectionStart = input.selectionEnd = 1;
    typeText('x');
    expect(liveTrails()).toHaveLength(1);
    expect(count('trail')).toBe(2);
    // 新的那道从插入的地方起头，不把后面的字拖上。
    expect(px(liveTrails()[0], '--fx-w')).toBeLessThanOrEqual(CHAR_PX);
  });

  it('does not drag the trail across text when the caret jumps forward', () => {
    const { input, typeText } = setup();
    typeText('abcdef');
    input.selectionStart = input.selectionEnd = 2;
    typeText('x');
    input.selectionStart = input.selectionEnd = input.value.length;
    typeText('y');
    expect(liveTrails()).toHaveLength(1);
    expect(px(liveTrails()[0], '--fx-w')).toBeLessThanOrEqual(CHAR_PX);
  });

  it('treats several inserts within one frame as one', () => {
    const { input, typeText } = setup();
    typeText('ab');
    const width = px(liveTrails()[0], '--fx-w');
    // 打得很快：三个字落在同一帧里才放。
    for (const ch of 'cde') {
      input.value += ch;
      input.selectionStart = input.selectionEnd = input.value.length;
      input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: ch }));
    }
    flushFrames();
    expect(count('trail')).toBe(1);
    expect(px(liveTrails()[0], '--fx-w')).toBeCloseTo(width + 3 * CHAR_PX, 0);
  });

  it('fades the trail when its line is scrolled away, but not when the line stays put', () => {
    const { input, typeText } = setup();
    typeText('ab');
    fire(input, new Event('scroll'));
    expect(liveTrails()).toHaveLength(1);
    Object.defineProperty(input, 'scrollTop', { configurable: true, value: 200 });
    fire(input, new Event('scroll'));
    expect(liveTrails()).toHaveLength(0);
  });

  it('lights only what was typed at the caret when it jumped within one frame', () => {
    const { input } = setup();
    // abcdef：在 a 后面插一个 x，同一帧里又到末尾打了一个 y。
    const at = (value: string, caret: number, data: string) => {
      input.value = value;
      input.selectionStart = input.selectionEnd = caret;
      input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data }));
    };
    at('axbcdef', 2, 'x');
    at('axbcdefy', 8, 'y');
    flushFrames();
    expect(liveTrails()).toHaveLength(1);
    // 只有 y 这一个字宽，没有把旧的 f 也照亮。
    expect(px(liveTrails()[0], '--fx-w')).toBeCloseTo(CHAR_PX, 0);
  });

  it('keeps the trail while an IME composition is open, then continues it', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    typeText('ab');
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    act(() => {
      vi.advanceTimersByTime(GLOW_TRAIL_IDLE_MS * 2);
    });
    expect(liveTrails()).toHaveLength(1);
    const width = px(liveTrails()[0], '--fx-w');
    input.value += '你好';
    input.selectionStart = input.selectionEnd = input.value.length;
    fire(input, new CompositionEvent('compositionend', { bubbles: true, data: '你好' }));
    expect(count('trail')).toBe(1);
    expect(px(liveTrails()[0], '--fx-w')).toBeGreaterThan(width);
  });

  it('respects the shared item cap', () => {
    fillLayer();
    const textarea = document.createElement('textarea');
    document.body.appendChild(textarea);
    giveSize(textarea);
    const effect = createGlowLineEffect();
    effect.onInsert(textarea, { length: 1, wordEnd: true, sentenceEnd: false });
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    effect.dispose();
    textarea.remove();
  });

  it('draws nothing for a hidden input', () => {
    const textarea = document.createElement('textarea');
    document.body.appendChild(textarea);
    const effect = createGlowLineEffect();
    effect.onInsert(textarea, { length: 1, wordEnd: true, sentenceEnd: false });
    expect(document.querySelector(`.${TYPING_EFFECT_LAYER_CLASS}`)).toBeNull();
    effect.dispose();
    textarea.remove();
  });
});

describe('combo', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  function setup() {
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'combo');
    const utils = render(<Harness />);
    const input = utils.getByTestId('input') as HTMLTextAreaElement;
    giveSize(input);
    const typeChar = (ch: string) => {
      input.value += ch;
      input.selectionStart = input.selectionEnd = input.value.length;
      typeInto(input, 'insertText', ch);
    };
    const typeText = (text: string) => {
      for (const ch of text) typeChar(ch);
    };
    // 聊天栏发出消息：输入框清空，再通知特效（App 的 submitDraft 就是这么做的）。
    const send = () => {
      input.value = '';
      notifyTypingEffectSend(input.closest('section'));
      flushFrames();
    };
    // 输入法组字：按 keys 下键，最后上屏 text。
    const ime = (keys: number, text: string) => {
      fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
      for (let i = 1; i <= keys; i += 1) {
        fire(input, new CompositionEvent('compositionupdate', { bubbles: true, data: 'x'.repeat(i) }));
      }
      input.value += text;
      input.selectionStart = input.selectionEnd = input.value.length;
      fire(input, new CompositionEvent('compositionend', { bubbles: true, data: text }));
    };
    return { input, typeChar, typeText, send, ime };
  }

  // 还挂着的计数（不算正在淡出的）。
  const counter = () => document.querySelector<HTMLElement>(
    `.${TYPING_EFFECT_ITEM_CLASS}--combo:not(.${TYPING_EFFECT_LEAVING_CLASS})`,
  );
  const shown = () => counter()?.querySelector('.neko-typing-combo__count')?.textContent;
  const grade = () => counter()?.querySelector('.neko-typing-combo__grade')?.textContent;

  it('shakes the input on every key without drawing at the caret, and shows the count once a combo builds up', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    const animate = vi.fn();
    Object.defineProperty(input, 'animate', { configurable: true, value: animate });
    typeText('ab');
    expect(animate).toHaveBeenCalledTimes(2);
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`)).toHaveLength(0);
    expect(counter()).toBeNull();
    typeText('c'.repeat(COMBO_SHOW_AT - 2));
    expect(shown()).toBe(String(COMBO_SHOW_AT));
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}--combo`)).toHaveLength(1);
  });

  it('presses the input straight down, picking up from where the last press left it', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    const cancel = vi.fn();
    const animate = vi.fn((..._args: unknown[]) => ({ cancel, playState: 'running' }));
    Object.defineProperty(input, 'animate', { configurable: true, value: animate });
    typeText('ab');
    expect(cancel).toHaveBeenCalledOnce();
    const frames = animate.mock.calls[0][0] as Array<{ translate: string }>;
    // 左右不动：看着的字不乱晃。
    frames.forEach((frame) => expect(Math.abs(parseFloat(frame.translate))).toBe(0));
    expect(parseFloat(frames[1].translate.split(' ')[1])).toBeGreaterThan(0);
    // 晴窗没有回弹：不会过头到原位上面去。
    frames.forEach((frame) => expect(parseFloat(frame.translate.split(' ')[1])).toBeGreaterThanOrEqual(0));
    // 还没弹完又按一下：从它现在的位置接着沉。
    input.style.setProperty('translate', '0px 6px');
    const real = window.getComputedStyle;
    vi.stubGlobal('getComputedStyle', (element: Element) => {
      const style = real(element);
      return element === input ? new Proxy(style, {
        get: (target, key) => (key === 'translate' ? '0px 6px' : Reflect.get(target, key)),
      }) : style;
    });
    typeText('c');
    expect((animate.mock.calls[2][0] as Array<{ translate: string }>)[0].translate).toBe('0px 6px');
  });

  it('counts characters, not UTF-16 units, so two rare characters are not a crit', () => {
    useFakeTimers();
    const { ime } = setup();
    ime(2, '𠮷𠮷');
    expect(count('crit')).toBe(0);
    ime(2, '𠮷𠮷');
    expect(shown()).toBe('4');
  });

  it('still crits when a key lands in the same frame as the IME commit', () => {
    useFakeTimers();
    const { input } = setup();
    input.value = '今天天气，';
    input.selectionStart = input.selectionEnd = input.value.length;
    input.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '今天天气' }));
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: '，' }));
    flushFrames();
    vi.advanceTimersByTime(400);
    expect(count('crit')).toBe(1);
    expect(shown()).toBe('9');
  });

  it('settles a combo sent in its very last moment instead of breaking it', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    typeText('abcd');
    vi.advanceTimersByTime(COMBO_TIMEOUT_MS - 5);
    input.value = '';
    notifyTypingEffectSend(input.closest('section'));
    vi.advanceTimersByTime(20);
    flushFrames();
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}--broken`)).toBeNull();
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}--sent`)).not.toBeNull();
  });

  it('does not count keys typed for the previous style', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'glow-line');
    window.dispatchEvent(new CustomEvent(TYPING_EFFECT_CHANGED_EVENT));
    input.value = 'abc';
    input.selectionStart = input.selectionEnd = 3;
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertFromPaste', data: 'abc' }));
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'combo');
    window.dispatchEvent(new CustomEvent(TYPING_EFFECT_CHANGED_EVENT));
    flushFrames();
    typeText('d');
    expect(counter()).toBeNull();
  });

  it('drops input still waiting for its frame when the style changed without an event', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'glow-line');
    window.dispatchEvent(new CustomEvent(TYPING_EFFECT_CHANGED_EVENT));
    input.value = 'abc';
    input.selectionStart = input.selectionEnd = 3;
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertFromPaste', data: 'abc' }));
    // 只改了值、没发事件：放之前才发现换了样式。
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'combo');
    flushFrames();
    expect(counter()).toBeNull();
    typeText('d');
    expect(counter()).toBeNull();
  });

  it('creates crit chips only in the dark theme, the one that draws them', () => {
    useFakeTimers();
    const { ime } = setup();
    for (let i = 0; i < 6; i += 1) ime(3, '今天天气真好');
    expect(count('crit')).toBe(6);
    expect(count('chip')).toBe(0);
    document.documentElement.setAttribute('data-theme', 'dark');
    ime(3, '今天天气真好');
    expect(count('chip')).toBeGreaterThan(0);
  });

  // macOS 的 WebKit：上屏前后会多报几次 input。
  it.each([
    ['deleteCompositionText and insertFromComposition before the commit', 'before'],
    ['a plain insertText after the commit, in the same frame', 'same-frame'],
    ['a plain insertText after the commit, a frame later', 'next-frame'],
  ])('counts one IME commit once: %s', (_name, order) => {
    useFakeTimers();
    const { input } = setup();
    const send = (type: string, data: string | null) => input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: type, data }));
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    if (order === 'before') send('deleteCompositionText', null);
    input.value = '你好世界';
    input.selectionStart = input.selectionEnd = 4;
    if (order === 'before') send('insertFromComposition', '你好世界');
    input.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '你好世界' }));
    if (order === 'next-frame') flushFrames();
    if (order !== 'before') send('insertText', '你好世界');
    flushFrames();
    vi.advanceTimersByTime(300);
    expect(count('crit')).toBe(1);
    expect(counter()?.querySelector('.neko-typing-combo__count')?.textContent).toBe('8');
    // 接着真的打一个字，照常算。
    input.value += 'a';
    input.selectionStart = input.selectionEnd = 5;
    send('insertText', 'a');
    flushFrames();
    vi.advanceTimersByTime(300);
    expect(counter()?.querySelector('.neko-typing-combo__count')?.textContent).toBe('9');
  });

  it('counts retyping the same text over a commit, once the commit is over', () => {
    useFakeTimers();
    const { input } = setup();
    input.value = '你好世界';
    input.selectionStart = input.selectionEnd = 4;
    fire(input, new CompositionEvent('compositionend', { bubbles: true, data: '你好世界' }));
    vi.advanceTimersByTime(300);
    expect(counter()?.querySelector('.neko-typing-combo__count')?.textContent).toBe('8');
    // 选中刚上屏的字，直接打（或换成）一样的：值没变，但确实又打了一次。
    typeInto(input, 'insertText', '你好世界');
    vi.advanceTimersByTime(300);
    expect(Number(counter()?.querySelector('.neko-typing-combo__count')?.textContent)).toBeGreaterThan(8);
  });

  it('bounces the count on ordinary keys again after a crit', () => {
    useFakeTimers();
    const { typeText, ime } = setup();
    ime(3, '今天天气真好');
    const number = () => counter()?.querySelector('.neko-typing-combo__count');
    expect(number()?.classList.contains('is-crit')).toBe(true);
    typeText('a');
    expect(number()?.classList.contains('is-crit')).toBe(false);
    expect(number()?.classList.contains('is-hit')).toBe(true);
  });

  it('warms the edge of the input with the grade, and lets it fade when the combo ends', () => {
    useFakeTimers();
    const { typeText, send } = setup();
    const aura = () => document.querySelector<HTMLElement>(`.${TYPING_EFFECT_ITEM_CLASS}--aura:not(.${TYPING_EFFECT_LEAVING_CLASS})`);
    typeText('a'.repeat(COMBO_GRADES[0].min - 1));
    expect(aura()).toBeNull();
    typeText('a');
    const low = px(aura() ?? undefined, '--fx-c');
    typeText('a'.repeat(COMBO_GRADES[2].min));
    expect(px(aura() ?? undefined, '--fx-c')).toBeGreaterThan(low);
    expect(count('aura')).toBe(1);
    send();
    expect(aura()).toBeNull();
  });

  it('follows the rounded capsule in the compact chat, not the square input inside it', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    const frame = document.createElement('div');
    frame.className = 'compact-chat-surface-frame';
    frame.style.borderRadius = '27px';
    const shell = input.closest('.composer-input-shell');
    if (shell) shell.className = '';
    input.parentElement?.insertBefore(frame, input);
    frame.appendChild(input);
    const observed: Element[] = [];
    vi.stubGlobal('ResizeObserver', class {
      observe(element: Element) { observed.push(element); }
      disconnect() {}
    });
    typeText('a'.repeat(COMBO_GRADES[0].min));
    expect(document.querySelector<HTMLElement>(`.${TYPING_EFFECT_ITEM_CLASS}--aura`)?.style.getPropertyValue('--fx-r')).toBe('27px');
    // 外框慢慢长高时输入框自己不再变：两个都要盯着。
    expect(observed).toEqual([input, frame]);
  });

  it('breaks the combo when the chat is folded away, instead of leaving the count behind', () => {
    useFakeTimers();
    let resized = () => {};
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resized = callback; }
      observe() {}
      disconnect() {}
    });
    const { input, typeText } = setup();
    typeText('a'.repeat(COMBO_GRADES[0].min));
    resized();
    expect(counter()).not.toBeNull();
    input.getBoundingClientRect = () => ({ x: 0, y: 0, left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0, toJSON: () => ({}) });
    resized();
    expect(counter()).toBeNull();
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}--aura:not(.${TYPING_EFFECT_LEAVING_CLASS})`)).toBeNull();
  });

  it('climbs through the grades and slams on each grade up', () => {
    useFakeTimers();
    const { typeText } = setup();
    typeText('a'.repeat(COMBO_GRADES[0].min - 1));
    expect(grade()).toBe('');
    typeText('a');
    expect(grade()).toBe(COMBO_GRADES[0].grade);
    expect(count('combo-shock')).toBe(1);
    typeText('a'.repeat(COMBO_GRADES[1].min - COMBO_GRADES[0].min));
    expect(grade()).toBe(COMBO_GRADES[1].grade);
    expect(counter()?.dataset.tier).toBe('1');
  });

  it('keeps the combo while typing within the window and breaks it after a pause', () => {
    useFakeTimers();
    const { typeText } = setup();
    typeText('abcd');
    vi.advanceTimersByTime(COMBO_TIMEOUT_MS - 100);
    typeText('e');
    expect(shown()).toBe('5');
    vi.advanceTimersByTime(COMBO_TIMEOUT_MS);
    expect(counter()).toBeNull();
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}--broken`)).not.toBeNull();
    typeText('abc');
    expect(shown()).toBe('3');
  });

  it('settles the combo right away when the message is sent', () => {
    useFakeTimers();
    const { typeText, send } = setup();
    typeText('hello');
    send();
    expect(counter()).toBeNull();
    const settled = document.querySelector<HTMLElement>(`.${TYPING_EFFECT_ITEM_CLASS}--sent`);
    expect(settled?.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(true);
    expect(settled?.classList.contains(`${TYPING_EFFECT_ITEM_CLASS}--record`)).toBe(false);
    expect(count('sweep')).toBe(1);
    // 结算完重新算：再打不接着上一条的数。
    typeText('abc');
    expect(shown()).toBe('3');
  });

  it('marks a new record only when a sent combo beats an earlier one', () => {
    useFakeTimers();
    const { typeText, send } = setup();
    const record = () => document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}--record`).length;
    // 每条之间等特效都散掉（假计时器不推进的话冲击线一直占着特效层的名额）。
    const round = (text: string) => {
      vi.advanceTimersByTime(3000);
      typeText(text);
      send();
    };
    const label = () => document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}--sent .neko-typing-combo__label`)?.textContent;
    round('abcde');
    expect(record()).toBe(0);
    const plain = label();
    round('abcd');
    expect(record()).toBe(0);
    round('abcdefg');
    expect(record()).toBe(1);
    expect(label()).not.toBe(plain);
  });

  it('only settles a combo that was showing, and a pause is never a send', () => {
    useFakeTimers();
    const { input, typeText, send } = setup();
    typeText('a');
    send();
    expect(count('sweep')).toBe(0);
    expect(count('combo')).toBe(0);
    typeText('abcd');
    input.value = '';
    vi.advanceTimersByTime(COMBO_TIMEOUT_MS);
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}--broken`)).not.toBeNull();
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}--sent`)).toBeNull();
  });

  it('counts the characters an IME commits, caps a paste, and ignores deletions', () => {
    useFakeTimers();
    const { input, typeText, ime } = setup();
    ime(2, '你好世');
    expect(shown()).toBe('3');
    input.value += 'pasted text';
    input.selectionStart = input.selectionEnd = input.value.length;
    typeInto(input, 'insertFromPaste', 'pasted text');
    expect(shown()).toBe('6');
    input.value = input.value.slice(0, -1);
    typeInto(input, 'deleteContentBackward', null);
    expect(shown()).toBe('6');
    typeText('x');
    expect(shown()).toBe('7');
    expect(count('crit')).toBe(0);
  });

  it('does not count the pinyin shown while composing, but keeps the combo alive', () => {
    useFakeTimers();
    const { input, typeText } = setup();
    const animate = vi.fn();
    Object.defineProperty(input, 'animate', { configurable: true, value: animate });
    typeText('abcd');
    const shakes = animate.mock.calls.length;
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    // 打了一长串拼音：不震，连击数也不动。
    for (let i = 1; i <= 8; i += 1) {
      vi.advanceTimersByTime(COMBO_TIMEOUT_MS / 2);
      fire(input, new CompositionEvent('compositionupdate', { bubbles: true, data: 'nihaoshi'.slice(0, i) }));
      expect(shown()).toBe('4');
    }
    // 拼音打了 COMBO_TIMEOUT_MS 的好几倍，连击还没断。
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}--broken`)).toBeNull();
    expect(animate.mock.calls.length).toBe(shakes);
    input.value += '你好';
    input.selectionStart = input.selectionEnd = input.value.length;
    fire(input, new CompositionEvent('compositionend', { bubbles: true, data: '你好' }));
    expect(shown()).toBe('6');
    // 上屏那一下才震。
    expect(animate.mock.calls.length).toBe(shakes + 1);
  });

  it('pinyin alone does not start a combo', () => {
    useFakeTimers();
    const { input } = setup();
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    for (let i = 1; i <= 6; i += 1) {
      fire(input, new CompositionEvent('compositionupdate', { bubbles: true, data: 'x'.repeat(i) }));
    }
    expect(count('combo')).toBe(0);
  });

  it('does not crit when the IME commits raw English letters', () => {
    useFakeTimers();
    const { ime } = setup();
    ime(6, 'nihaoa');
    expect(count('crit')).toBe(0);
    vi.advanceTimersByTime(300);
    expect(shown()).toBe('6');
  });

  it('crits when the IME commits a long run at once', () => {
    useFakeTimers();
    const { ime } = setup();
    const phrase = '今天天气真好';
    expect(phrase.length).toBeGreaterThanOrEqual(COMBO_CRIT_MIN_CHARS);
    ime(3, phrase);
    const bonus = Math.min(COMBO_CRIT_MAX_HITS, phrase.length * 2);
    // 数字一格一格滚上去，不是一下跳到头。
    expect(Number(shown())).toBeLessThan(bonus);
    vi.advanceTimersByTime(300);
    expect(shown()).toBe(String(bonus));
    expect(count('crit')).toBe(1);
    const tag = counter()?.querySelector<HTMLElement>('.neko-typing-combo__crit');
    expect(tag?.classList.contains('is-on')).toBe(true);
    expect(tag?.textContent).toContain(`+${bonus}`);
    ime(0, '一二三四五六七八九十');
    vi.advanceTimersByTime(300);
    expect(shown()).toBe(String(bonus + COMBO_CRIT_MAX_HITS));
  });

  it('removes the count when the effect is turned off', () => {
    const { typeText } = setup();
    typeText('abcd');
    expect(counter()).not.toBeNull();
    setEnabled(false);
    expect(document.querySelector(`.${TYPING_EFFECT_ITEM_CLASS}--combo`)).toBeNull();
  });

  it('maps combos to grades', () => {
    expect(comboTier(0)).toBe(-1);
    expect(comboTier(COMBO_GRADES[0].min)).toBe(0);
    expect(comboTier(COMBO_GRADES[COMBO_GRADES.length - 1].min + 500)).toBe(COMBO_GRADES.length - 1);
  });

  it('respects the shared item cap and draws nothing for a hidden input', () => {
    const hidden = document.createElement('textarea');
    document.body.appendChild(hidden);
    const effect = createComboEffect();
    effect.onInsert(hidden, { length: 1, wordEnd: false, sentenceEnd: false });
    expect(document.querySelector(`.${TYPING_EFFECT_LAYER_CLASS}`)).toBeNull();
    fillLayer();
    giveSize(hidden);
    for (let i = 0; i < 10; i += 1) effect.onInsert(hidden, { length: 1, wordEnd: false, sentenceEnd: false });
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    effect.dispose();
    hidden.remove();
  });
});

// 按 style 挂好聊天栏：typeChar 逐字打（光标在末尾），ime 组字后上屏。
function setupStyle(style: string) {
  setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
  setSetting(TYPING_EFFECT_STYLE_SETTING, style);
  const utils = render(<Harness />);
  const input = utils.getByTestId('input') as HTMLTextAreaElement;
  giveSize(input);
  const typeChar = (ch: string, inputType = 'insertText') => {
    input.value += ch;
    input.selectionStart = input.selectionEnd = input.value.length;
    typeInto(input, inputType, ch);
  };
  const ime = (text: string) => {
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    fire(input, new CompositionEvent('compositionupdate', { bubbles: true, data: 'ni' }));
    typeInto(input, 'insertCompositionText', 'ni', true);
    input.value += text;
    input.selectionStart = input.selectionEnd = input.value.length;
    fire(input, new CompositionEvent('compositionend', { bubbles: true, data: text }));
  };
  return { ...utils, input, typeChar, ime };
}

const items = (variant: string) => Array.from(document.querySelectorAll<HTMLElement>(`.${TYPING_EFFECT_ITEM_CLASS}--${variant}`));
const prop = (element: HTMLElement | undefined, name: string) => element?.style.getPropertyValue(name) ?? '';

describe('paw prints', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('drops a paw at the end of a word or an IME commit, not after every letter', () => {
    useFakeTimers();
    const { typeChar, ime } = setupStyle('paw');
    typeChar('h');
    typeChar('i');
    expect(count('paw')).toBe(0);
    typeChar(' ');
    expect(count('paw')).toBe(1);
    vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    ime('你好');
    expect(count('paw')).toBe(2);
  });

  it('cycles the paws upper-right, lower-left, upper-left, lower-right, then upper-right again', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('paw');
    // 打五个两个字母的词（每个隔开最短间隔）：光标每次右移三个字，爪印按 PAW_STEPS 换落点。
    for (let i = 0; i < 5; i += 1) {
      typeChar('a');
      typeChar('b');
      typeChar(' ');
      vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    }
    const paws = items('paw');
    expect(paws).toHaveLength(5);
    const order = [0, 1, 2, 3, 0];
    // 每一脚的角度有一点点随机，但不会歪过表里那一步 3°。
    paws.forEach((paw, index) => {
      expect(Math.abs(px(paw, '--fx-tilt') - PAW_STEPS[order[index]].tilt)).toBeLessThanOrEqual(3);
    });
    // 去掉光标每次右移的那三个字，剩下的横竖偏移就是表里的那一步。
    const baseX = px(paws[0], '--fx-x') - PAW_STEPS[0].dx;
    const baseY = px(paws[0], '--fx-y') - PAW_STEPS[0].dy;
    paws.forEach((paw, index) => {
      expect(px(paw, '--fx-x')).toBeCloseTo(baseX + index * 3 * CHAR_PX + PAW_STEPS[order[index]].dx);
      expect(px(paw, '--fx-y')).toBeCloseTo(baseY + PAW_STEPS[order[index]].dy);
    });
    // 右上、左上在上面，左下、右下在下面；右上、右下在右边，左下、左上在左边。
    expect(PAW_STEPS.map((step) => step.name)).toEqual(['upper-right', 'lower-left', 'upper-left', 'lower-right']);
    PAW_STEPS.forEach((step) => {
      expect(step.dy < 0).toBe(step.name.startsWith('upper'));
      expect(step.dx > 0).toBe(step.name.endsWith('right'));
      // 上面那只脚爪尖往上外八、下面那只往下，左右对称。
      expect(step.tilt < 0).toBe(step.name.startsWith('upper'));
      expect(Math.abs(step.tilt)).toBe(Math.abs(PAW_STEPS[0].tilt));
    });
  });

  it('centers the paw under the gap after a word, not under the word itself', () => {
    const { typeChar } = setupStyle('paw');
    typeChar('a');
    typeChar('b');
    typeChar(' ');
    // 输入框左边在 10px，一个字 8px：空格从 26px 到 34px，正中 30px。
    expect(px(items('paw')[0], '--fx-x')).toBeCloseTo(30 + PAW_STEPS[0].dx);
  });

  it('puts the paw just ahead of a word ended by punctuation', () => {
    const { typeChar } = setupStyle('paw');
    typeChar('a');
    typeChar('b');
    typeChar(',');
    // 逗号后面的光标在 34px，爪印在它前面一点（不往左跑到字底下）。
    expect(px(items('paw')[0], '--fx-x')).toBeGreaterThan(34);
  });

  it('drops a paw once typing letters and digits pauses, not while still typing', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('paw');
    for (const ch of 'hello123') {
      typeChar(ch);
      vi.advanceTimersByTime(PAW_PAUSE_MS - 100);
    }
    expect(count('paw')).toBe(0);
    vi.advanceTimersByTime(100);
    flushFrames();
    const paws = items('paw');
    expect(paws).toHaveLength(1);
    // 落在光标（8 个字后面，10 + 64 = 74px）前面一点。
    expect(px(paws[0], '--fx-x')).toBeGreaterThan(74);
    // 接着敲空格：离刚才那只太近，不再叠一只。
    typeChar(' ');
    vi.advanceTimersByTime(PAW_PAUSE_MS);
    expect(count('paw')).toBe(1);
  });

  it('drops no pause paw if the text changed, a line broke or the message went out first', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('paw');
    typeChar('a');
    typeChar('\n', 'insertLineBreak');
    vi.advanceTimersByTime(PAW_PAUSE_MS);
    expect(count('paw')).toBe(0);
    typeChar('b');
    input.value = '';
    notifyTypingEffectSend(input.closest('section'));
    vi.advanceTimersByTime(PAW_PAUSE_MS);
    flushFrames();
    expect(count('paw')).toBe(0);
    typeChar('c');
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    vi.advanceTimersByTime(PAW_PAUSE_MS);
    expect(count('paw')).toBe(0);
  });

  it('starts over from the first step after a pause', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('paw');
    const word = () => ['a', 'b', ' '].forEach((ch) => typeChar(ch));
    word();
    vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    word();
    vi.advanceTimersByTime(5000);
    word();
    const paws = items('paw');
    expect(Math.abs(px(paws[paws.length - 1], '--fx-tilt') - PAW_STEPS[0].tilt)).toBeLessThanOrEqual(3);
  });

  it('does not stack paws when space is held down', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('paw');
    typeChar(' ');
    typeChar(' ');
    typeChar(' ');
    expect(count('paw')).toBe(1);
    // 一直按着：时间够了也要离开够远才落，脚印隔开、不叠。
    for (let i = 0; i < 12; i += 1) {
      vi.advanceTimersByTime(PAW_MIN_GAP_MS);
      typeChar(' ');
    }
    const xs = items('paw').map((paw) => px(paw, '--fx-x'));
    expect(xs.length).toBeGreaterThan(1);
    expect(xs.length).toBeLessThan(13);
    xs.slice(1).forEach((x, index) => expect(x - xs[index]).toBeGreaterThanOrEqual(PAW_MIN_SPACING_PX));
  });

  it('never lets paws on a line overlap when typing short words fast', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('paw');
    // 「a 」「I 」、逗号后跟空格：词尾挨得很近。
    for (const ch of 'a I go, ok. a b c ') {
      typeChar(ch);
      vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    }
    const xs = items('paw').map((paw) => px(paw, '--fx-x')).sort((a, b) => a - b);
    expect(xs.length).toBeGreaterThan(2);
    xs.slice(1).forEach((x, index) => expect(x - xs[index]).toBeGreaterThanOrEqual(PAW_MIN_SPACING_PX));
  });

  it('drops one paw for a comma followed by a space', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('paw');
    typeChar('o');
    typeChar('k');
    typeChar(',');
    vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    typeChar(' ');
    expect(count('paw')).toBe(1);
  });

  it('drops nothing while composing, deleting or breaking a line', () => {
    const { input, typeChar } = setupStyle('paw');
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    typeInto(input, 'insertCompositionText', 'n', true);
    fire(input, new CompositionEvent('compositionupdate', { bubbles: true, data: 'n' }));
    typeInto(input, 'deleteContentBackward', null);
    typeChar('\n', 'insertLineBreak');
    expect(count('paw')).toBe(0);
  });

  it('lifts the paws whose words were deleted, and keeps the rest', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('paw');
    typeChar('a');
    typeChar('b');
    typeChar(' ');
    vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    typeChar('c');
    typeChar('d');
    typeChar(' ');
    const [first, second] = items('paw');
    input.value = input.value.slice(0, -3);
    input.selectionStart = input.selectionEnd = input.value.length;
    typeInto(input, 'deleteContentBackward', null);
    expect(first.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(false);
    expect(second.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(true);
  });

  it('lifts the paws under words that were replaced or pushed along by an insert before them', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('paw');
    ['a', 'b', ' '].forEach((ch) => typeChar(ch));
    vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    ['c', 'd', ' '].forEach((ch) => typeChar(ch));
    const [first, second] = items('paw');
    // 选中后一个词直接打字换掉。
    input.value = 'ab x';
    input.selectionStart = input.selectionEnd = 4;
    typeInto(input, 'insertText', 'x');
    expect(first.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(false);
    expect(second.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(true);
    // 在最前面插字：后面的词都被挤走了。
    input.value = 'XYZab x';
    input.selectionStart = input.selectionEnd = 3;
    typeInto(input, 'insertFromPaste', 'XYZ');
    expect(first.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(true);
  });

  it('drops no word-end paw on the blank line when a space and a line break share a frame', () => {
    useFakeTimers();
    const { input } = setupStyle('paw');
    input.value = 'ab ';
    input.selectionStart = input.selectionEnd = 3;
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: ' ' }));
    input.value = 'ab \n';
    input.selectionStart = input.selectionEnd = 4;
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertLineBreak', data: null }));
    flushFrames();
    expect(count('paw')).toBe(0);
  });

  it('drops no pause paw on the blank line when a letter and a line break share a frame', () => {
    useFakeTimers();
    const { input } = setupStyle('paw');
    input.value = 'a';
    input.selectionStart = input.selectionEnd = 1;
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: 'a' }));
    input.value = 'a\n';
    input.selectionStart = input.selectionEnd = 2;
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertLineBreak', data: null }));
    flushFrames();
    vi.advanceTimersByTime(PAW_PAUSE_MS + 10);
    expect(count('paw')).toBe(0);
  });

  it('drops no pause paw after the style was changed without an event', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('paw');
    typeChar('a');
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'combo');
    vi.advanceTimersByTime(PAW_PAUSE_MS + 10);
    expect(count('paw')).toBe(0);
  });

  it('drops no pause paw after the setting was turned off without an event', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('paw');
    typeChar('a');
    setSetting(TYPING_EFFECT_ENABLED_SETTING, false);
    vi.advanceTimersByTime(PAW_PAUSE_MS + 10);
    expect(count('paw')).toBe(0);
  });

  it('lifts every paw once the message is sent', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('paw');
    typeChar('a');
    typeChar('b');
    typeChar(' ');
    vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    typeChar('c');
    typeChar('d');
    typeChar(' ');
    input.value = '';
    notifyTypingEffectSend(input.closest('section'));
    flushFrames();
    const paws = items('paw');
    expect(paws).toHaveLength(2);
    paws.forEach((paw) => expect(paw.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(true));
  });

  it('lifts a paw from how it looks right now, so a faded one does not flash back', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('paw');
    typeChar(' ');
    const [paw] = items('paw');
    paw.style.opacity = '0.08';
    input.value = '';
    notifyTypingEffectSend(input.closest('section'));
    flushFrames();
    expect(prop(paw, '--fx-from-o')).toBe('0.08');
    expect(stylesCss).toMatch(/@keyframes neko-typing-paw-lift\s*\{\s*(from|0%)\s*\{[^}]*--fx-from-o/);
  });

  it('lifts the paws left behind when a new row pushes their words up, and lets the next one land', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('paw');
    ['a', 'b', ' '].forEach((ch) => typeChar(ch));
    const [old] = items('paw');
    // 小窗多出一行：底边不动，上面的字整体上移。
    const box = input.getBoundingClientRect();
    input.getBoundingClientRect = () => ({ ...box, y: 0, top: 0, height: 60, toJSON: () => ({}) });
    typeChar('c');
    expect(old.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(true);
    vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    typeChar(' ');
    const landed = items('paw').filter((paw) => !paw.classList.contains(TYPING_EFFECT_LEAVING_CLASS));
    expect(landed).toHaveLength(1);
  });

  it('leaves the paws alone while their words stay put', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('paw');
    for (const ch of 'ab cd ef') {
      typeChar(ch);
      vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    }
    items('paw').forEach((paw) => expect(paw.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(false));
  });

  it('lands where the words will come to rest while the compact input is still sliding up', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('paw');
    typeChar(' ');
    const resting = px(items('paw')[0], '--fx-y') - PAW_STEPS[0].dy;
    items('paw').forEach((paw) => paw.remove());
    vi.advanceTimersByTime(5000);
    const box = input.getBoundingClientRect();
    input.getBoundingClientRect = () => ({ ...box, y: box.y + 14, top: box.top + 14, bottom: box.bottom + 14, toJSON: () => ({}) });
    const real = window.getComputedStyle.bind(window);
    const spy = vi.spyOn(window, 'getComputedStyle').mockImplementation((element, pseudo) => {
      const style = real(element, pseudo);
      if (element === input) Object.defineProperty(style, 'translate', { configurable: true, value: '0px 14px' });
      return style;
    });
    typeChar(' ');
    spy.mockRestore();
    expect(px(items('paw')[0], '--fx-y') - PAW_STEPS[0].dy).toBeCloseTo(resting);
  });

  it('keeps the paw until its own animation ends, not its glow ring', () => {
    const { typeChar } = setupStyle('paw');
    typeChar(' ');
    const [paw] = items('paw');
    const ringEnd = new Event('animationend') as AnimationEvent;
    Object.defineProperty(ringEnd, 'pseudoElement', { value: '::after' });
    paw.dispatchEvent(ringEnd);
    expect(paw.isConnected).toBe(true);
    paw.dispatchEvent(new Event('animationend'));
    expect(paw.isConnected).toBe(false);
  });

  it('respects the shared item cap and draws nothing for a hidden input', () => {
    const hidden = document.createElement('textarea');
    document.body.appendChild(hidden);
    const effect = createPawEffect();
    effect.onInsert(hidden, { length: 1, wordEnd: true, sentenceEnd: false });
    expect(document.querySelector(`.${TYPING_EFFECT_LAYER_CLASS}`)).toBeNull();
    fillLayer();
    giveSize(hidden);
    effect.onInsert(hidden, { length: 1, wordEnd: true, sentenceEnd: false });
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    effect.dispose();
    hidden.remove();
  });
});

describe('music notes', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('floats one note per input, at most one per short gap', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('notes');
    typeChar('a');
    expect(count('note')).toBe(1);
    typeChar('b');
    expect(count('note')).toBe(1);
    vi.advanceTimersByTime(NOTES_MIN_GAP_MS);
    typeChar('c');
    expect(count('note')).toBe(2);
  });

  it('floats a single note for a sentence end, an IME commit or a paste', () => {
    useFakeTimers();
    const { input, typeChar, ime } = setupStyle('notes');
    typeChar('。');
    expect(count('note')).toBe(1);
    vi.advanceTimersByTime(NOTES_MIN_GAP_MS);
    ime('你好世界。');
    expect(count('note')).toBe(2);
    vi.advanceTimersByTime(NOTES_MIN_GAP_MS);
    input.value += 'hello world. ';
    input.selectionStart = input.selectionEnd = input.value.length;
    typeInto(input, 'insertFromPaste', 'hello world. ');
    expect(count('note')).toBe(3);
  });

  it('picks a random note and rise, never the same note twice in a row', () => {
    useFakeTimers();
    const random = vi.spyOn(Math, 'random').mockReturnValue(0);
    const { typeChar } = setupStyle('notes');
    for (const ch of 'abcd') {
      typeChar(ch);
      vi.advanceTimersByTime(NOTES_MIN_GAP_MS);
    }
    const glyphs = items('note').map((note) => prop(note, '--fx-glyph'));
    expect(glyphs).toHaveLength(4);
    glyphs.slice(1).forEach((glyph, index) => expect(glyph).not.toBe(glyphs[index]));

    random.mockReturnValue(0.999);
    typeChar('e');
    const notes = items('note');
    expect(px(notes[notes.length - 1], '--fx-rise')).toBeGreaterThan(px(notes[0], '--fx-rise'));
  });

  it('has a shape in the stylesheet for every kind of note', () => {
    expect(NOTE_GLYPHS.length).toBeGreaterThanOrEqual(10);
    NOTE_GLYPHS.forEach((glyph) => expect(stylesCss).toContain(`--fx-note-${glyph}: url(`));
  });

  it('floats nothing while composing, deleting or breaking a line', () => {
    const { input, typeChar } = setupStyle('notes');
    fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    typeInto(input, 'insertCompositionText', 'n', true);
    fire(input, new CompositionEvent('compositionupdate', { bubbles: true, data: 'n' }));
    typeInto(input, 'deleteContentBackward', null);
    typeChar('\n', 'insertLineBreak');
    expect(count('note')).toBe(0);
  });

  it('respects the shared item cap and draws nothing for a hidden input', () => {
    const hidden = document.createElement('textarea');
    document.body.appendChild(hidden);
    const effect = createNotesEffect();
    effect.onInsert(hidden, { length: 1, wordEnd: false, sentenceEnd: false });
    expect(document.querySelector(`.${TYPING_EFFECT_LAYER_CLASS}`)).toBeNull();
    fillLayer();
    giveSize(hidden);
    effect.onInsert(hidden, { length: 1, wordEnd: false, sentenceEnd: false });
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    effect.dispose();
    hidden.remove();
  });
});

describe('while the compact input is still sliding up to a new line', () => {
  const SLIDE_PX = 22;

  // 输入框被 translate 推低 SLIDE_PX：量到的框和算出来的 translate 都变。
  const slide = (input: HTMLTextAreaElement) => {
    const box = input.getBoundingClientRect();
    input.getBoundingClientRect = () => ({
      ...box, y: box.y + SLIDE_PX, top: box.top + SLIDE_PX, bottom: box.bottom + SLIDE_PX, toJSON: () => ({}),
    });
    const real = window.getComputedStyle.bind(window);
    vi.spyOn(window, 'getComputedStyle').mockImplementation((element, pseudo) => {
      const style = real(element, pseudo);
      if (element === input) Object.defineProperty(style, 'translate', { configurable: true, value: `0px ${SLIDE_PX}px` });
      return style;
    });
  };

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it.each([
    ['glow-line', 'trail'],
    ['glow-line', 'tip'],
    ['starburst', 'charge'],
    ['paw', 'paw'],
    ['notes', 'note'],
    ['combo', 'combo'],
    ['combo', 'crit'],
  ])('%s places its %s where the words come to rest', (style, variant) => {
    useFakeTimers();
    vi.spyOn(Math, 'random').mockReturnValue(0.5);
    const place = (sliding: boolean) => {
      const { input, typeChar, unmount } = setupStyle(style);
      if (sliding) slide(input);
      'abcd '.split('').forEach((ch) => typeChar(ch));
      fire(input, new CompositionEvent('compositionend', { bubbles: true, data: '今天天气' }));
      const [first] = items(variant);
      const y = px(first, '--fx-y');
      unmount();
      document.querySelectorAll(`.${TYPING_EFFECT_LAYER_CLASS}`).forEach((node) => node.remove());
      return y;
    };
    const resting = place(false);
    expect(resting).not.toBeNaN();
    expect(place(true)).toBeCloseTo(resting);
  });

  it('does not press the input on top of the slide, which moves the same property', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('combo');
    const animate = vi.fn(() => ({ cancel: vi.fn(), playState: 'running' }));
    let running: Array<{ id: string }> = [{ id: 'compact-input-rows' }];
    Object.defineProperty(input, 'animate', { configurable: true, value: animate });
    Object.defineProperty(input, 'getAnimations', { configurable: true, value: () => running });
    typeChar('a');
    expect(animate).not.toHaveBeenCalled();
    // 滑完了照常沉。
    running = [];
    typeChar('b');
    expect(animate).toHaveBeenCalledOnce();
  });
});

describe('when something else pushes the input away', () => {
  // 完整聊天窗里弹出回复选项：输入行被顶上去，大小不变，也没有人打字。
  const moveTo = (input: HTMLTextAreaElement, left: number, top: number, height = 40) => {
    input.getBoundingClientRect = () => ({
      x: left, y: top, left, top, right: left + 200, bottom: top + height, width: 200, height, toJSON: () => ({}),
    });
  };
  const spots = () => Array.from(document.querySelectorAll<HTMLElement>(`.${TYPING_EFFECT_ITEM_CLASS}`))
    .map((item) => [px(item, '--fx-x'), px(item, '--fx-y')]);

  it.each(['glow-line', 'starburst', 'combo', 'paw', 'notes'])('%s goes along with it', (style) => {
    const { input, typeChar } = setupStyle(style);
    'abcdefg '.split('').forEach((ch) => typeChar(ch));
    const before = spots();
    expect(before.length).toBeGreaterThan(0);
    moveTo(input, 16, -80);
    flushFrames();
    const after = spots();
    expect(after).toHaveLength(before.length);
    after.forEach(([x, y], index) => {
      expect(x - before[index][0]).toBeCloseTo(6, 0);
      expect(y - before[index][1]).toBeCloseTo(-100, 0);
    });
    // 停在新位置上，不会一直挪。
    flushFrames();
    expect(spots()).toEqual(after);
  });

  it('keeps dragging the same glow from the new place', () => {
    const { input, typeChar } = setupStyle('glow-line');
    'abc'.split('').forEach((ch) => typeChar(ch));
    const [trail] = liveTrails();
    const width = px(trail, '--fx-w');
    // 挪开和下一个字落在同一帧里。
    moveTo(input, 10, -80);
    typeChar('d');
    expect(count('trail')).toBe(1);
    expect(liveTrails()[0]).toBe(trail);
    expect(px(trail, '--fx-w')).toBeCloseTo(width + CHAR_PX, 0);
  });

  it('keeps the paws where they are under their words when typing goes on', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('paw');
    'ab '.split('').forEach((ch) => typeChar(ch));
    moveTo(input, 10, -80);
    flushFrames();
    vi.advanceTimersByTime(300);
    'cd '.split('').forEach((ch) => typeChar(ch));
    const paws = items('paw');
    expect(paws).toHaveLength(2);
    paws.forEach((paw) => expect(paw.classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(false));
    // 走路接着上一步，不从头迈。
    expect(px(paws[1], '--fx-y')).toBeGreaterThan(px(paws[0], '--fx-y'));
  });

  it('takes along a paw that only landed after typing paused', () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('paw');
    'hello'.split('').forEach((ch) => typeChar(ch));
    // 等停手的这一会儿屏幕上什么也没有，已经不在看了。
    flushFrames();
    expect(frames).toHaveLength(0);
    vi.advanceTimersByTime(PAW_PAUSE_MS);
    const [[x, y]] = spots();
    flushFrames();
    moveTo(input, 10, -80);
    flushFrames();
    expect(spots()).toEqual([[x, expect.closeTo(y - 100, 0)]]);
  });

  it.each([
    ['starburst', 'burst', STARBURST_IDLE_MS],
    ['paw', 'paw', PAW_PAUSE_MS],
  ])('does not move a %s twice when it goes off right after the input moved', (style, variant, wait) => {
    useFakeTimers();
    const { input, typeChar } = setupStyle(style);
    if (variant === 'paw') {
      // 先留一只在屏幕上，输入框的旧位置才一直记着。
      'ab '.split('').forEach((ch) => typeChar(ch));
      vi.advanceTimersByTime(PAW_MIN_GAP_MS);
    }
    'cdef'.split('').forEach((ch) => typeChar(ch));
    // 挪开之后，下一帧还没到，停顿的计时先到了。
    moveTo(input, 10, -80);
    vi.advanceTimersByTime(wait);
    const landed = items(variant)[items(variant).length - 1];
    const y = px(landed, '--fx-y');
    expect(y).toBeLessThan(0);
    flushFrames();
    expect(px(landed, '--fx-y')).toBeCloseTo(y, 0);
  });

  it.each(['glow-line', 'starburst', 'combo', 'paw', 'notes'])('%s also goes along when the size changes without typing', (style) => {
    const { input, typeChar } = setupStyle(style);
    'abcdefg '.split('').forEach((ch) => typeChar(ch));
    const before = spots();
    moveTo(input, 16, -80, 60);
    flushFrames();
    spots().forEach(([x, y], index) => {
      expect(x - before[index][0]).toBeCloseTo(6, 0);
      expect(y - before[index][1]).toBeCloseTo(-100, 0);
    });
  });

  it('leaves a line wrapping while typing to what already handles it', () => {
    const { input, typeChar } = setupStyle('notes');
    typeChar('a');
    const [before] = spots();
    // 打的这个字把输入框撑高了一行。
    moveTo(input, 10, 0, 60);
    typeChar('b');
    expect(spots()[0]).toEqual(before);
  });

  it('does not chase the input into the yarn ball', async () => {
    const { input, typeChar } = setupStyle('notes');
    typeChar('a');
    const before = spots();
    input.parentElement?.setAttribute('inert', '');
    await act(async () => { await Promise.resolve(); });
    moveTo(input, 100, 90, 10);
    flushFrames();
    expect(spots()).toEqual(before);
  });

  it('stops looking once nothing is left on screen', () => {
    const { typeChar } = setupStyle('paw');
    'ab '.split('').forEach((ch) => typeChar(ch));
    expect(frames).toHaveLength(1);
    items('paw').forEach((paw) => paw.remove());
    flushFrames();
    expect(frames).toHaveLength(0);
  });
});

describe('when the chat bar starts folding into the yarn ball', () => {
  // 一开始收，外层就标上 inert；输入框要等收完（约 1 秒）才拿掉。
  const fold = async (input: HTMLTextAreaElement) => {
    input.parentElement?.setAttribute('inert', '');
    await act(async () => { await Promise.resolve(); });
  };
  const left = (variant: string) => items(variant).filter((item) => !item.classList.contains(TYPING_EFFECT_LEAVING_CLASS));

  it.each([
    ['glow-line', ['trail']],
    ['starburst', ['charge']],
    ['paw', ['paw']],
    ['combo', ['combo', 'aura']],
  ])('%s takes down what it left hanging', async (style, variants) => {
    useFakeTimers();
    const { container, input, typeChar } = setupStyle(style);
    const bar = document.createElement('div');
    input.parentElement?.insertBefore(bar, input);
    bar.appendChild(input);
    'abcdefg '.split('').forEach((ch) => typeChar(ch));
    variants.forEach((variant) => expect(left(variant).length).toBeGreaterThan(0));
    // 别处变成 inert（比如别的面板）不算。
    const other = document.createElement('div');
    container.querySelector('section')?.appendChild(other);
    other.setAttribute('inert', '');
    await act(async () => { await Promise.resolve(); });
    variants.forEach((variant) => expect(left(variant).length).toBeGreaterThan(0));
    await fold(input);
    variants.forEach((variant) => expect(left(variant)).toHaveLength(0));
    // 收着的时候也不会再到点冒出来。
    vi.advanceTimersByTime(3000);
    expect(count('burst')).toBe(0);
  });

  it('hurries the notes still floating to their end', async () => {
    const { input, typeChar } = setupStyle('notes');
    typeChar('a');
    const [note] = items('note');
    const updatePlaybackRate = vi.fn();
    Object.defineProperty(note, 'getAnimations', { configurable: true, value: () => [{ updatePlaybackRate }] });
    await fold(input);
    expect(updatePlaybackRate).toHaveBeenCalledOnce();
    expect(updatePlaybackRate.mock.calls[0][0]).toBeGreaterThan(1);
  });

  it('still settles a combo sent in the same frame', async () => {
    useFakeTimers();
    const { input, typeChar } = setupStyle('combo');
    'abcd'.split('').forEach((ch) => typeChar(ch));
    // 最后一个字和发送、收起都在同一帧里：还没画出来，也要先算进去再结算。
    input.value += 'e';
    input.selectionStart = input.selectionEnd = input.value.length;
    input.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: 'e' }));
    input.value = '';
    notifyTypingEffectSend(input.closest('section'));
    await fold(input);
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}--sent`)).toHaveLength(1);
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}--broken`)).toHaveLength(0);
    expect(document.querySelector('.neko-typing-combo__count')?.textContent).toBe('5');
    // 原来那一帧到了也不再结算第二次。
    flushFrames();
    expect(count('sweep')).toBe(1);
  });
});

describe('keeping clear of the text', () => {
  const LINE_PX = 20;

  // 有几个换行，光标就在第几行。
  beforeEach(() => {
    Object.defineProperty(HTMLSpanElement.prototype, 'offsetTop', {
      configurable: true,
      get(this: HTMLSpanElement) {
        return ((this.previousSibling?.textContent ?? '').split('\n').length - 1) * LINE_PX;
      },
    });
  });

  afterEach(() => {
    delete (HTMLSpanElement.prototype as unknown as Record<string, unknown>).offsetTop;
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  const type = (style: string, before: string, text: string, after = '') => {
    const utils = setupStyle(style);
    utils.input.style.lineHeight = `${LINE_PX}px`;
    utils.input.value = before + text + after;
    utils.input.selectionStart = utils.input.selectionEnd = (before + text).length;
    typeInto(utils.input, 'insertText', text);
    return utils;
  };
  const last = (variant: string) => items(variant)[items(variant).length - 1];

  it('knows whether a line of text shows above the caret', () => {
    const { input } = setupStyle('notes');
    input.style.paddingTop = '12px';
    const caret = { x: 0, lineHeight: LINE_PX };
    expect(hasLineAbove(input, { ...caret, top: 32 })).toBe(false);
    expect(hasLineAbove(input, { ...caret, top: 52 })).toBe(true);
    // 滚动后上一行已经滚出去了：上面没有看得见的字。
    input.scrollTop = 32;
    expect(hasLineAbove(input, { ...caret, top: 20 })).toBe(false);
  });

  it('measures a caret at the end of the text without needing room for one more character', () => {
    // 行尾正好放得下空格：光标还在这一行，占位的字要是有宽度就会被挤到下一行。
    const markers: string[] = [];
    Object.defineProperty(HTMLSpanElement.prototype, 'offsetTop', {
      configurable: true,
      get(this: HTMLSpanElement) {
        markers.push(this.textContent ?? '');
        return 0;
      },
    });
    const { unmount } = type('glow-line', 'ab', ' ');
    expect(markers[0]).toBe('');
    unmount();
    // 最后是换行：空的占位撑不出新的一行，要有一个字。
    markers.length = 0;
    type('glow-line', 'ab\n', '\n');
    expect(markers[0]).not.toBe('');
  });

  it('stops at the edge of the text when spaces hang past the end of a full line, and keeps one trail', () => {
    // 输入框 10–210px，右边 150px 留给按钮：字排到 60px 为止，后面的空格挂在行尾，光标不再往右。
    const { input, typeChar } = setupStyle('glow-line');
    input.style.paddingRight = '150px';
    'abcdef'.split('').forEach((ch) => typeChar(ch));
    const [trail] = liveTrails();
    const headOf = () => px(trail, '--fx-x') + px(trail, '--fx-w');
    expect(headOf()).toBeCloseTo(58);
    typeChar(' ');
    typeChar(' ');
    typeChar(' ');
    expect(headOf()).toBeCloseTo(60);
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}--trail`)).toHaveLength(1);
  });

  it('puts the word star under the gap after the word, on the glow line', () => {
    type('glow-line', 'ab', ' ');
    // 空格从 16px 到 24px，正中 20px；输入框左边在 10px。
    expect(px(last('tip'), '--fx-x')).toBe(30);
    expect(px(last('tip'), '--fx-y')).toBe(20 + LINE_PX + 3);
  });

  it('floats notes from above the first line, whichever line is being typed', () => {
    const { unmount } = type('notes', '', 'a');
    const first = px(last('note'), '--fx-y');
    unmount();
    document.querySelectorAll(`.${TYPING_EFFECT_LAYER_CLASS}`).forEach((node) => node.remove());
    type('notes', 'ab\n', 'c');
    expect(px(last('note'), '--fx-y')).toBe(first);
  });

  it('bursts beside the caret and smaller when a line of text is above', () => {
    const { unmount } = type('starburst', '', '。');
    expect(prop(last('burst'), '--fx-k')).toBe('1');
    unmount();
    document.querySelectorAll(`.${TYPING_EFFECT_LAYER_CLASS}`).forEach((node) => node.remove());
    type('starburst', 'ab\n', '。');
    expect(Number(prop(last('burst'), '--fx-k'))).toBeLessThan(1);
    expect(px(last('burst'), '--fx-y')).toBe(20 + LINE_PX + LINE_PX / 2);
  });

  it('shoots the crit lines away from the text just typed', () => {
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'combo');
    const { input, ime } = setupStyle('combo');
    ime('今天天气真好');
    const caretX = 10 + input.value.length * CHAR_PX;
    expect(px(last('crit'), '--fx-x')).toBeGreaterThanOrEqual(caretX);
    items('chip').forEach((chip) => expect(px(chip, '--fx-dx')).toBeGreaterThan(0));
    const rays = Array.from(last('crit').querySelectorAll<HTMLElement>('.neko-typing-crit__ray'));
    expect(rays.length).toBeGreaterThan(4);
    rays.forEach((ray) => expect(Math.abs(px(ray, '--ray-a'))).toBeLessThan(90));
  });

  it.each([['glow-line', 'trail', 'tip'], ['starburst', 'charge', 'burst']])(
    'clears the %s effect as soon as the message is sent',
    (style, held, transient) => {
      useFakeTimers();
      const { input, typeChar } = setupStyle(style);
      typeChar('。');
      vi.advanceTimersByTime(GLOW_TIP_MIN_GAP_MS);
      typeChar('a');
      const updatePlaybackRate = vi.fn();
      last(transient).getAnimations = () => [{ updatePlaybackRate } as unknown as Animation];
      expect(last(held).classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(false);
      input.value = '';
      notifyTypingEffectSend(input.closest('section'));
      flushFrames();
      expect(last(held).classList.contains(TYPING_EFFECT_LEAVING_CLASS)).toBe(true);
      expect(updatePlaybackRate).toHaveBeenCalledOnce();
      expect(updatePlaybackRate.mock.calls[0][0]).toBeGreaterThan(1);
    },
  );

  it('moves the combo count along when the input grows, and stops watching afterwards', () => {
    useFakeTimers();
    let resized = () => {};
    const disconnect = vi.fn();
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resized = callback; }
      observe() {}
      disconnect() { disconnect(); }
    });
    const { input, typeChar } = setupStyle('combo');
    for (const ch of 'abcd') typeChar(ch);
    const before = px(last('combo'), '--fx-y');
    const rect = input.getBoundingClientRect();
    input.getBoundingClientRect = () => ({ ...rect, top: rect.top - 15, height: rect.height + 15 });
    resized();
    expect(px(last('combo'), '--fx-y')).toBe(before - 15);
    expect(disconnect).not.toHaveBeenCalled();
    vi.advanceTimersByTime(COMBO_TIMEOUT_MS + 10);
    expect(disconnect).toHaveBeenCalled();
  });

  it('sways consecutive notes to opposite sides', () => {
    useFakeTimers();
    const { typeChar } = setupStyle('notes');
    for (const ch of 'abcd') {
      typeChar(ch);
      vi.advanceTimersByTime(NOTES_MIN_GAP_MS);
    }
    const sides = items('note').map((note) => Math.sign(px(note, '--fx-dx')));
    expect(sides).toHaveLength(4);
    sides.slice(1).forEach((value, index) => expect(value).toBe(-sides[index]));
  });
});

describe('word ends in every language', () => {
  it('ends a word on spaces and the punctuation of all eight languages', () => {
    [' ', '　', ',', '.', '!', '?', '，', '。', '！', '？', '、', '」', '》', '”', '»', ')', ']'].forEach((mark) => {
      expect(isWordEndInsert(mark, false)).toBe(true);
    });
    // ’ 是智能标点换上去的撇号：don’t 还没打完。
    ['a', '7', 'é', 'ж', '«', '¿', '¡', '’'].forEach((ch) => expect(isWordEndInsert(ch, false)).toBe(false));
  });

  it('counts Chinese and Japanese commits as words, but not a Korean syllable or a dead-key letter', () => {
    expect(isWordEndInsert('你好', true)).toBe(true);
    expect(isWordEndInsert('好', true)).toBe(true);
    expect(isWordEndInsert('こんにちは', true)).toBe(true);
    expect(isWordEndInsert('テスト', true)).toBe(true);
    expect(isWordEndInsert('、', true)).toBe(true);
    // 韩文一个音节一上屏、西语葡语的死键拼字：还在词中间。
    expect(isWordEndInsert('안', true)).toBe(false);
    expect(isWordEndInsert('é', true)).toBe(false);
    expect(isWordEndInsert('ã', true)).toBe(false);
    // 拆成两个码点的 é、死键配不上时一起上屏的 's：也还在词中间。
    expect(isWordEndInsert('e\u0301', true)).toBe(false);
    expect(isWordEndInsert("'s", true)).toBe(false);
    // 输入法里直接回车上屏的一串字母：算一个词。
    expect(isWordEndInsert('hello', true)).toBe(true);
  });
});

// 八种语言各自平常是怎么打字的：直接按键（key，逐字）、中日输入法上屏（ime）、
// 韩文一个音节组一次字（syllables）、西语葡语的死键拼出带重音的字母（dead）。
type TypingStep = { key: string } | { ime: string } | { syllables: string } | { dead: string };
const LANGUAGE_TYPING: Record<string, TypingStep[]> = {
  'zh-CN': [{ ime: '你好' }, { key: '，' }, { ime: '今天天气很好' }, { key: '。' }],
  'zh-TW': [{ ime: '你好' }, { key: '，' }, { ime: '今天天氣很好' }, { key: '。' }],
  ja: [{ ime: 'こんにちは' }, { ime: '、' }, { ime: '今日はいい天気です' }, { ime: '。' }],
  ko: [{ syllables: '안녕' }, { key: ' ' }, { syllables: '하세요' }, { key: '. ' }],
  en: [{ key: 'Hi there. ' }],
  ru: [{ key: '«Привет», мир. ' }],
  es: [{ key: '¿Qu' }, { dead: 'é' }, { key: '? Est' }, { dead: 'á' }, { key: ' bien. ' }],
  pt: [{ key: 'Ol' }, { dead: 'á' }, { key: ', tudo bem? N' }, { dead: 'ã' }, { key: 'o. ' }],
};
// 每种样式打一遍下来一定要出现的东西。
const STYLE_MARKS: Record<string, string[]> = {
  'glow-line': ['trail', 'tip'],
  starburst: ['burst'],
  combo: ['combo'],
  paw: ['paw'],
  notes: ['note'],
};
// 只在打完一个词时才出现的东西：词中间（字母、韩文音节、死键拼字）不能冒出来。
const WORD_END_MARKS = ['tip', 'paw'];
// 每一下之间隔开的时间：比各样式的最短间隔都长，比停顿落爪、收尾迸开都短。
const LANGUAGE_STEP_MS = 200;

describe.each(Object.keys(STYLE_MARKS))('the %s style in every language', (style) => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it.each(Object.keys(LANGUAGE_TYPING))('%s', (language) => {
    useFakeTimers();
    const { input, typeChar, ime } = setupStyle(style);
    const variantOf = (element: Element) => Array.from(element.classList)
      .find((name) => name.startsWith(`${TYPING_EFFECT_ITEM_CLASS}--`))?.slice(TYPING_EFFECT_ITEM_CLASS.length + 2);
    const all = () => Array.from(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`));
    const seen = new Set<string>();
    const step = (label: string, run: () => void, midWord: boolean) => {
      const before = new Set(all());
      run();
      flushFrames();
      const fresh = all().filter((element) => !before.has(element)).map(variantOf);
      fresh.forEach((variant) => variant && seen.add(variant));
      if (midWord) expect(fresh.filter((variant) => WORD_END_MARKS.includes(variant ?? '')), label).toEqual([]);
      // 音符：每输入一下都飘一个。
      if (style === 'notes') expect(fresh.filter((variant) => variant === 'note'), label).toHaveLength(1);
      vi.advanceTimersByTime(LANGUAGE_STEP_MS);
    };
    const compose = (text: string, composing: string) => {
      fire(input, new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
      fire(input, new CompositionEvent('compositionupdate', { bubbles: true, data: composing }));
      typeInto(input, 'insertCompositionText', composing, true);
      input.value += text;
      input.selectionStart = input.selectionEnd = input.value.length;
      fire(input, new CompositionEvent('compositionend', { bubbles: true, data: text }));
    };
    LANGUAGE_TYPING[language].forEach((part) => {
      if ('key' in part) {
        Array.from(part.key).forEach((ch) => step(ch, () => typeChar(ch), /[\p{L}\p{N}]/u.test(ch)));
      } else if ('ime' in part) {
        step(part.ime, () => ime(part.ime), false);
      } else if ('syllables' in part) {
        Array.from(part.syllables).forEach((syllable) => step(syllable, () => compose(syllable, syllable.normalize('NFD')), true));
      } else {
        step(part.dead, () => compose(part.dead, '´'), true);
      }
    });
    STYLE_MARKS[style].forEach((mark) => expect(seen.has(mark), `${mark} in ${[...seen].join(', ')}`).toBe(true));
  });
});
