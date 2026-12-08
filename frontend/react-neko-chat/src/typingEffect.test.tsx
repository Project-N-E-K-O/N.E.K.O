import { act, render } from '@testing-library/react';
import { useRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  DEFAULT_TYPING_EFFECT_STYLE,
  GLOW_TIP_MIN_GAP_MS,
  GLOW_TRAIL_IDLE_MS,
  GLOW_TRAIL_MAX_PX,
  STARBURST_IDLE_MS,
  TYPING_EFFECT_CHANGED_EVENT,
  TYPING_EFFECT_ITEM_CLASS,
  TYPING_EFFECT_LAYER_CLASS,
  TYPING_EFFECT_LEAVING_CLASS,
  TYPING_EFFECT_ENABLED_SETTING,
  TYPING_EFFECT_MAX_ITEMS,
  TYPING_EFFECT_STYLE_SETTING,
  createGlowLineEffect,
  createStarburstEffect,
  endsSentence,
  findSentenceStart,
  isSentenceEndInsert,
  readTypingEffectEnabled,
  readTypingEffectStyle,
  useTypingEffect,
} from './typingEffect';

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
  delete (HTMLSpanElement.prototype as unknown as Record<string, unknown>).offsetLeft;
  vi.unstubAllGlobals();
  delete settings[TYPING_EFFECT_ENABLED_SETTING];
  delete settings[TYPING_EFFECT_STYLE_SETTING];
  document.querySelectorAll(`.${TYPING_EFFECT_LAYER_CLASS}`).forEach((node) => node.remove());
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
    setSetting(TYPING_EFFECT_STYLE_SETTING, 'paw');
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

  it('bursts when typing pauses, and the held star goes away', () => {
    useFakeTimers();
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
    expect(endsSentence('Hello.')).toBe(true);
    expect(endsSentence('好。」 ')).toBe(true);
    expect(endsSentence('3.14')).toBe(false);
  });

  it('finds where the current sentence starts', () => {
    expect(findSentenceStart('你好。今天也想聊天。', 10)).toBe(3);
    expect(findSentenceStart('hello world!', 12)).toBe(0);
    expect(findSentenceStart('第一行\n第二行', 7)).toBe(4);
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
