import { act, render } from '@testing-library/react';
import { useRef } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import {
  DEFAULT_TYPING_EFFECT_STYLE,
  TYPING_EFFECT_CHANGED_EVENT,
  TYPING_EFFECT_ITEM_CLASS,
  TYPING_EFFECT_LAYER_CLASS,
  TYPING_EFFECT_MAX_ITEMS,
  TYPING_EFFECT_STORAGE_KEY,
  TYPING_EFFECT_STYLE_STORAGE_KEY,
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

function setEnabled(enabled: boolean) {
  window.localStorage.setItem(TYPING_EFFECT_STORAGE_KEY, enabled ? 'true' : 'false');
  window.dispatchEvent(new CustomEvent(TYPING_EFFECT_CHANGED_EVENT));
}

afterEach(() => {
  window.localStorage.removeItem(TYPING_EFFECT_STORAGE_KEY);
  window.localStorage.removeItem(TYPING_EFFECT_STYLE_STORAGE_KEY);
  document.querySelectorAll(`.${TYPING_EFFECT_LAYER_CLASS}`).forEach((node) => node.remove());
});

describe('typing effect settings', () => {
  it('is off unless explicitly enabled', () => {
    expect(readTypingEffectEnabled()).toBe(false);
    window.localStorage.setItem(TYPING_EFFECT_STORAGE_KEY, 'true');
    expect(readTypingEffectEnabled()).toBe(true);
  });

  it('falls back to the default style for missing or unknown values', () => {
    expect(readTypingEffectStyle()).toBe(DEFAULT_TYPING_EFFECT_STYLE);
    window.localStorage.setItem(TYPING_EFFECT_STYLE_STORAGE_KEY, 'paw');
    expect(readTypingEffectStyle()).toBe(DEFAULT_TYPING_EFFECT_STYLE);
    window.localStorage.setItem(TYPING_EFFECT_STYLE_STORAGE_KEY, 'glow-line');
    expect(readTypingEffectStyle()).toBe('glow-line');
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

  it('adds a star at the end of a word or an IME commit, not after every letter', () => {
    window.localStorage.setItem(TYPING_EFFECT_STORAGE_KEY, 'true');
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
    window.localStorage.setItem(TYPING_EFFECT_STORAGE_KEY, 'true');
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

describe('renderGlowLine', () => {
  it('caps how many effect items are alive at once', () => {
    const textarea = document.createElement('textarea');
    document.body.appendChild(textarea);
    giveSize(textarea);
    for (let i = 0; i < TYPING_EFFECT_MAX_ITEMS + 10; i += 1) renderGlowLine(textarea, { length: 1, wordEnd: true });
    expect(document.querySelectorAll(`.${TYPING_EFFECT_ITEM_CLASS}`).length).toBe(TYPING_EFFECT_MAX_ITEMS);
    textarea.remove();
  });

  it('draws nothing for a hidden input', () => {
    const textarea = document.createElement('textarea');
    document.body.appendChild(textarea);
    expect(renderGlowLine(textarea, { length: 1, wordEnd: true })).toBe(0);
    expect(document.querySelector(`.${TYPING_EFFECT_LAYER_CLASS}`)).toBeNull();
    textarea.remove();
  });
});
