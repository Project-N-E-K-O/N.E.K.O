import { act, render } from '@testing-library/react';
import { useRef } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  DEFAULT_TYPING_EFFECT_STYLE,
  STARBURST_IDLE_MS,
  TYPING_EFFECT_CHANGED_EVENT,
  TYPING_EFFECT_ITEM_CLASS,
  TYPING_EFFECT_LAYER_CLASS,
  TYPING_EFFECT_ENABLED_SETTING,
  TYPING_EFFECT_MAX_ITEMS,
  TYPING_EFFECT_STYLE_SETTING,
  createStarburstEffect,
  findSentenceStart,
  readTypingEffectEnabled,
  readTypingEffectStyle,
  renderGlowLine,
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

function typeInto(element: HTMLElement, inputType: string, data: string | null = 'a', isComposing = false) {
  element.dispatchEvent(new InputEvent('input', { bubbles: true, inputType, data, isComposing }));
}

const count = (variant: string) => document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}--${variant}`).length;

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
    expect(count('line')).toBe(0);

    act(() => setEnabled(true));
    typeInto(input, 'insertText');
    expect(count('line')).toBe(1);

    act(() => setEnabled(false));
    typeInto(input, 'insertText');
    expect(count('line')).toBe(1);
  });

  it('picks up a setting changed without an event before drawing', () => {
    const { getByTestId } = render(<Harness />);
    const input = getByTestId('input');
    giveSize(input);
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    typeInto(input, 'insertText');
    expect(count('line')).toBe(1);
  });

  it('adds a star at the end of a word or an IME commit, not after every letter', () => {
    setSetting(TYPING_EFFECT_ENABLED_SETTING, true);
    const { getByTestId } = render(<Harness />);
    const input = getByTestId('input');
    giveSize(input);

    typeInto(input, 'insertText', 'a');
    expect(count('tip')).toBe(0);
    typeInto(input, 'insertText', ' ');
    expect(count('tip')).toBe(1);
    typeInto(input, 'insertText', '，');
    expect(count('tip')).toBe(2);

    input.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '你好' }));
    expect(count('tip')).toBe(3);
    expect(count('line')).toBe(4);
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
    return { ...utils, input, typeChar };
  }

  const charge = () => document.querySelector<HTMLElement>(`.${TYPING_EFFECT_ITEM_CLASS}--charge`);

  it('builds up one star while typing instead of a star per letter', () => {
    vi.useFakeTimers();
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
    vi.useFakeTimers();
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
    vi.useFakeTimers();
    const { typeChar } = setup();
    typeChar('a');
    typeChar('b');
    typeChar('。');
    expect(count('burst')).toBe(1);
    expect(charge()).toBeNull();
  });

  it('quietly drops the held star when the message was sent before the pause', () => {
    vi.useFakeTimers();
    const { input, typeChar } = setup();
    typeChar('a');
    input.value = '';
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    });
    expect(charge()).toBeNull();
    expect(count('burst')).toBe(0);
  });

  it('removes the held star when the effect is turned off', () => {
    vi.useFakeTimers();
    const { typeChar } = setup();
    typeChar('a');
    expect(charge()).not.toBeNull();
    act(() => setEnabled(false));
    expect(charge()).toBeNull();
  });

  it('does not burst while an IME composition is still open', () => {
    vi.useFakeTimers();
    const { input, typeChar } = setup();
    typeChar('a');
    input.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS * 3);
    });
    expect(count('burst')).toBe(0);
    expect(charge()).not.toBeNull();

    // 上屏后照常重新计时，停顿后迸开。
    input.value += '你好';
    input.selectionStart = input.selectionEnd = input.value.length;
    input.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '你好' }));
    act(() => {
      vi.advanceTimersByTime(STARBURST_IDLE_MS + 10);
    });
    expect(count('burst')).toBe(1);
  });

  it('still settles the held star after a cancelled IME composition', () => {
    vi.useFakeTimers();
    const { input, typeChar } = setup();
    typeChar('a');
    input.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    input.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '' }));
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
    for (let i = 0; i < TYPING_EFFECT_MAX_ITEMS; i += 1) renderGlowLine(textarea, { length: 1, wordEnd: false, sentenceEnd: false });
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    const effect = createStarburstEffect();
    effect.onInsert(textarea, { length: 1, wordEnd: false, sentenceEnd: false });
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    effect.dispose();
    textarea.remove();
  });

  it('finds where the current sentence starts', () => {
    expect(findSentenceStart('你好。今天也想聊天。', 10)).toBe(3);
    expect(findSentenceStart('hello world!', 12)).toBe(0);
    expect(findSentenceStart('第一行\n第二行', 7)).toBe(4);
  });
});

describe('renderGlowLine', () => {
  it('caps how many effect items are alive at once', () => {
    const textarea = document.createElement('textarea');
    document.body.appendChild(textarea);
    giveSize(textarea);
    for (let i = 0; i < TYPING_EFFECT_MAX_ITEMS + 10; i += 1) renderGlowLine(textarea, { length: 1, wordEnd: true, sentenceEnd: false });
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    textarea.remove();
  });

  it('draws nothing for a hidden input', () => {
    const textarea = document.createElement('textarea');
    document.body.appendChild(textarea);
    expect(renderGlowLine(textarea, { length: 1, wordEnd: true, sentenceEnd: false })).toBe(0);
    expect(document.querySelector(`.${TYPING_EFFECT_LAYER_CLASS}`)).toBeNull();
    textarea.remove();
  });
});
