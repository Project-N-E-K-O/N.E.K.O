import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';

beforeAll(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  Range.prototype.getClientRects = () => [];
  Range.prototype.getBoundingClientRect = () => new DOMRect();
  window.eval(readFileSync(resolve(process.cwd(), '../../static/canvas/vendor/codemirror/codemirror.js'), 'utf8'));
});
afterEach(() => { document.body.replaceChildren(); });

it('opens inherited-property extensions as plain text and keeps unclaimed editors read-only through restoration', () => {
  const element = document.createElement('neko-inline-code'); element.dataset.lang = '__proto__'; element.readOnly = true;
  const source = document.createElement('textarea'); source.value = 'original'; element.append(source); document.body.append(element);
  expect(element.view).toBeTruthy(); expect(element.view.state.readOnly).toBe(true);
  expect(element.view.contentDOM.getAttribute('contenteditable')).toBe('false');
  element.setSession({ version: 1, state: { doc: 'restored' } });
  expect(element.view.state.readOnly).toBe(true); expect(element.value).toBe('restored');
  element.readOnly = false;
  expect(element.view.state.readOnly).toBe(false); expect(element.view.contentDOM.getAttribute('contenteditable')).toBe('true');
  element.readOnly = true; expect(element.view.state.readOnly).toBe(true);
});

it('does not report a reading-state change when only the read-only configuration toggles', () => {
  const element = document.createElement('neko-inline-code'); element.readOnly = true;
  const source = document.createElement('textarea'); source.value = 'unchanged'; element.append(source); document.body.append(element);
  const changed = vi.fn(), input = vi.fn();
  element.addEventListener('sessionchange', changed); element.addEventListener('input', input);
  element.readOnly = false; element.readOnly = true; element.readOnly = false;
  expect(changed).not.toHaveBeenCalled(); expect(input).not.toHaveBeenCalled();
  element.view.dispatch({ selection: { anchor: 3 } });
  expect(changed).toHaveBeenCalledTimes(1); expect(input).not.toHaveBeenCalled();
});

it('round-trips real CodeMirror document, selection, history and scroll without echoing remote edits', async () => {
  const errors = vi.fn(event => event.preventDefault());
  const loggedErrors = vi.spyOn(console, 'error');
  window.addEventListener('error', errors);
  const create = () => {
    const element = document.createElement('neko-inline-code');
    const textarea = document.createElement('textarea'); textarea.value = 'abc';
    element.append(textarea); document.body.append(element); return element;
  };
  const first = create();
  first.view.dispatch({ changes: { from: 0, insert: 'X' }, selection: { anchor: 1 }, userEvent: 'input' });
  const session = JSON.parse(JSON.stringify(first.getSession()));
  expect(session.state.doc).toBe('Xabc');
  expect(session.state.history.done.length).toBeGreaterThan(0);
  session.scroll = { top: 20, left: 5 };
  const second = create(), input = vi.fn(), changed = vi.fn();
  second.addEventListener('input', input); second.addEventListener('sessionchange', changed);
  second.setSession(session);
  expect(second.value).toBe('Xabc');
  expect(second.getSession().state).toEqual(session.state);
  second.view.scrollDOM.dispatchEvent(new Event('scroll'));
  expect(input).not.toHaveBeenCalled(); expect(changed).not.toHaveBeenCalled();
  second.view.scrollDOM.scrollTop = 30;
  second.view.scrollDOM.dispatchEvent(new Event('scroll'));
  expect(changed).toHaveBeenCalledTimes(1);
  second.view.contentDOM.dispatchEvent(new KeyboardEvent('keydown', { key: 'z', code: 'KeyZ', ctrlKey: true, bubbles: true, cancelable: true }));
  expect(second.value).toBe('abc');
  expect(input).toHaveBeenCalledTimes(1);
  expect(() => second.setSession({ ...session, version: 999 })).toThrow('Invalid code editor session');
  expect(second.value).toBe('abc');
  const count = input.mock.calls.length;
  second.setSession({ version: 1, state: { doc: 'fresh native content' } });
  expect(second.value).toBe('fresh native content');
  expect(input).toHaveBeenCalledTimes(count);
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  window.removeEventListener('error', errors);
  expect(errors).not.toHaveBeenCalled();
  expect(loggedErrors).not.toHaveBeenCalled();
  loggedErrors.mockRestore();
});
