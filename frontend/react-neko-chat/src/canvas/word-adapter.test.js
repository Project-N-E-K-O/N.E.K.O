import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, expect, it, vi } from 'vitest';

const source = readFileSync(resolve(process.cwd(), '../../static/canvas/vendor/ooxml-word/adapter.mjs'), 'utf8');
afterEach(() => { delete window.WordEditorKit; vi.restoreAllMocks(); document.body.replaceChildren(); });

it('restores a passive Word selection without focusing and applies the requested locale', async () => {
  const element = document.createElement('div'); element.attachShadow({ mode: 'open' });
  element.shadowRoot.innerHTML = '<div class="dve-canvas"></div>';
  const focus = vi.fn(), dispatch = vi.fn();
  let selection = { from: 1, to: 1 };
  const doc = { content: { size: 100 }, resolve: position => ({ pos: position }) };
  const view = { state: { doc, get tr() { return { setSelection(value) { selection = value; return this; } }; } }, dispatch };
  Object.assign(element, { core: { view }, load: vi.fn(async () => {}), updateComplete: Promise.resolve(),
    focusText: focus, getTextSelection: () => selection,
    getStatusProps: () => ({ zoom: 100, onZoomChange: vi.fn() }),
    getNavigationProps: () => ({ page: 1, onGoToPage: vi.fn(), onViewModeChange: vi.fn() }) });
  const createElement = document.createElement.bind(document);
  vi.spyOn(document, 'createElement').mockImplementation((name, options) => name === 'docx-editor' ? element : createElement(name, options));
  const TextSelection = { between: (from, to) => ({ from: from.pos, to: to.pos }) };
  const normalizeEditorLocale = vi.fn(() => 'en');
  new Function('registerDocxEditor', 'TextSelection', 'normalizeEditorLocale', source.replace(/^import .*;\n/gm, ''))(() => {}, TextSelection, normalizeEditorLocale);
  const container = createElement('div'); document.body.append(container);
  const editor = window.WordEditorKit.mount(container, { bytes: new Uint8Array([1]), title: 'test.docx', locale: 'ja' });
  await editor.ready;
  const state = { version: 1, zoom: 1, page: 1, selection: { from: 20, to: 20 }, scroll: { top: 60, left: 0 } };
  await editor.restoreSession(state);
  expect(normalizeEditorLocale).toHaveBeenCalledWith('ja');
  expect(element.locale).toBe('en'); expect(editor.getSession().selection).toEqual(state.selection);
  expect(editor.getSession().scroll.top).toBe(60); expect(dispatch).toHaveBeenCalledOnce(); expect(focus).not.toHaveBeenCalled();
  editor.focus(); expect(focus).toHaveBeenCalledOnce();
  await editor.restoreSession({ ...state, selection: { from: -20, to: 200 } });
  expect(editor.getSession().selection).toEqual({ from: 0, to: 100 });
  // The vendor getter sorts its bounds. Only the underlying selection retains direction.
  selection = { from: 5, to: 20 };
  view.state.selection = { anchor: 20, head: 5 };
  const backwards = editor.getSession();
  expect(backwards.selection).toEqual({ from: 5, to: 20, anchor: 20, head: 5 });
  await editor.restoreSession(backwards);
  expect(selection).toEqual({ from: 20, to: 5 });
  expect(focus).toHaveBeenCalledOnce(); editor.destroy();
});
