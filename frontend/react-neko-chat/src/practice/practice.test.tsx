import { act, fireEvent, waitFor } from '@testing-library/react';
import script from '../../../../static/tutorial/yui15/chat.js?raw';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { LifeAction, LifeSnapshot } from '@neko/shared-contracts';
import { mount, unmount } from '../export';
import type { ChatWindowProps } from '../App';

type Receipt = { ok: boolean; reason?: string; action: string; choiceId?: string; method?: string };
type Bridge = {
  open(step: Record<string, unknown>): Promise<Receipt>;
  close(runId: string): void;
};
const w = window as typeof window & { NekoYui15Chat: Bridge };
const demo = [{role:'assistant', text:'demo-1', time:'17:59:50'}, {role:'user', text:'demo-2'}];
const choices = [{id:'left',text:'go left'}, {id:'right',text:'go right'}];
const submit = vi.fn();
const sideEffect = vi.fn();
const regular: ChatWindowProps = {
  compactChatState:'input', messages:[
    {id:'ordinary', role:'assistant', author:'A', time:'', blocks:[{type:'text', text:'ordinary message'}]},
  ],
  onComposerSubmit:submit, onAvatarInteraction:sideEffect, onAvatarToolStateChange:sideEffect,
  onGalgameModeToggle:sideEffect, onGalgameOptionSelect:sideEffect, onComposerScreenshot:sideEffect,
  onComposerImportImage:sideEffect, onMessageAction:sideEffect, onTranslateToggle:sideEffect,
};
let root: HTMLElement;
function find(selector:string) {
  const el = document.querySelector<HTMLElement>(selector);
  if (!el) throw Error('Missing ' + selector);
  return el;
}
function start(mode:'compact'|'full') {
  act(() => { mount(root,{...regular,chatSurfaceMode:mode}); });
  sideEffect.mockClear();
}
function step(action:string, extras:Record<string,unknown> = {}) {
  let result!: Promise<Receipt>;
  act(() => { result = w.NekoYui15Chat.open({runId:'run',stepId:action,action,...extras}); });
  return result;
}
async function ready(id:string) {
  await waitFor(() => expect(root.querySelector('[data-yui15-step]')?.getAttribute('data-yui15-step')).toBe(id));
}
function finish() {
  act(() => w.NekoYui15Chat.close('run'));
}
async function tool(selector:string) {
  await waitFor(() => expect(find(selector)).not.toBeDisabled());
  fireEvent.click(find(selector));
}

beforeEach(() => {
  vi.clearAllMocks();
  document.body.innerHTML = '<div id="react-chat-window-overlay"><div id="react-chat-window-root"></div>' +
    '<div id="react-chat-window-header-actions"><button id="exportConversationButton"></button></div></div>';
  root = find('#react-chat-window-root');
  vi.stubGlobal('reactChatWindowHost', {openWindow:vi.fn(),closeWindow:vi.fn()});
  if (!w.NekoYui15Chat) {
    window.history.replaceState(null,'','/');
    window.eval(script);
  }
});
afterEach(() => {
  finish();
  act(() => unmount(root));
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

function cue(stepId: string, text: string) {
  act(() => {
    expect(window.NekoChatWindow!.practice.setCue(root, { runId: 'run', stepId, text })).toBe(true);
  });
}

it('refits a long reply when the send button frees space after the last text update', async () => {
  start('compact');
  const preview = step('view');
  await ready('view');
  await preview;
  const speech = find('.compact-chat-speech');
  const text = find('.compact-chat-capsule-text');
  const view = find('.compact-chat-speech-view');
  let width = 250;
  Object.defineProperty(text, 'scrollWidth', { configurable: true, value: 312 });
  Object.defineProperty(view, 'clientWidth', { configurable: true, get: () => width });
  cue('view', 'えっ、私に「あーん」してくれるの？');
  const shift = () => text.style.getPropertyValue('--compact-speech-shift');
  expect(shift()).toBe('-62px');
  const end = (target: HTMLElement, name: string) => {
    const event = new Event('transitionend', { bubbles: true });
    Object.defineProperty(event, 'propertyName', { value: name });
    fireEvent(target, event);
  };
  width = 286;
  end(text, 'max-width');
  end(speech, 'opacity');
  expect(shift()).toBe('-62px');
  end(speech, 'max-width');
  expect(shift()).toBe('-26px');
  width = 320;
  end(speech, 'max-width');
  expect(shift()).toBe('0px');
  expect(view.style.getPropertyValue('--compact-speech-fade-l')).toBe('0px');
  finish();
});

it('keeps the practice reading position until a compact reply is sent', async () => {
  start('compact');
  const sent = step('send', { messages:demo, draft:'reply' });
  await ready('send');
  const scroll = find('.compact-export-history-scroll');
  Object.defineProperties(scroll, { scrollHeight:{ value:640 }, clientHeight:{ value:200 } });
  scroll.scrollTop = 120;
  fireEvent.scroll(scroll);
  fireEvent.change(find('.composer-input'), { target:{ value:'edited' } });
  expect(scroll.scrollTop).toBe(120);
  fireEvent.click(find('.compact-input-tool-toggle'));
  expect(await sent).toMatchObject({ ok:true, method:'button' });
  expect(scroll).toHaveTextContent('edited');
  expect(scroll.scrollTop).toBeGreaterThanOrEqual(scroll.scrollHeight - scroll.clientHeight);
  expect(submit).not.toHaveBeenCalled();
});

it('moves the greeting into history without leaving an empty ticker over the prepared reply', async () => {
  start('compact');
  const line = 'Hello, it’s Yui!';
  const preview = step('view');
  await ready('view');
  await preview;
  cue('view', line);
  expect(find('.compact-chat-capsule-text')).toHaveTextContent(line);

  const sent = step('send', {
    messages: [{ role: 'assistant', text: line }], draft: 'Hello?', fixedDraft: true,
  });
  await ready('send');
  expect(find('.compact-export-history-message')).toHaveTextContent(line);
  expect(find('textarea.composer-input')).toHaveValue('Hello?');
  expect(find('.compact-chat-capsule-text')).toBeEmptyDOMElement();
  expect(find('.compact-chat-speech')).not.toHaveAttribute('data-speech-position', 'ticker');
  expect(find('.compact-chat-speech-label')).not.toBeVisible();

  fireEvent.click(find('.send-button-circle[type=submit]'));
  expect(await sent).toMatchObject({ok:true, method:'button'});
  cue('send', 'Next line');
  expect(find('.compact-chat-capsule-text')).toHaveTextContent('Next line');
  expect(find('.compact-chat-speech')).toHaveAttribute('data-speech-position', 'inline');
  expect(submit).not.toHaveBeenCalled();
  finish();
});

it('limits captions to the mounted practice step and clears them on replacement', async () => {
  start('compact');
  const set = window.NekoChatWindow!.practice.setCue;
  const line = { runId: 'run', stepId: 'view', text: 'first cue' };
  expect(set(root, line)).toBe(false);
  const view = step('view');
  await ready('view');
  expect(await view).toMatchObject({ ok: true });
  expect(find('.compact-chat-surface-shell textarea.composer-input')).toBeVisible();
  cue('view', 'x'.repeat(2048));
  cue('view', line.text);
  expect(set(null as never, line)).toBe(false);
  expect(set(document.body, line)).toBe(false);
  expect(set(root, null as never)).toBe(false);
  expect(set(root, { ...line, runId: 'different' })).toBe(false);
  expect(set(root, { ...line, stepId: 'different' })).toBe(false);
  expect(set(root, { ...line, text: 3 as never })).toBe(false);
  expect(set(root, { ...line, text: 'x'.repeat(2049) })).toBe(false);
  expect(find('.compact-chat-capsule-text')).toHaveTextContent(line.text);
  const next = step('choice', { choices });
  await ready('choice');
  expect(root).not.toHaveTextContent(line.text);
  expect(set(root, line)).toBe(false);
  cue('choice', 'new question');
  fireEvent.click(find('.composer-galgame-option'));
  expect(await next).toMatchObject({ ok: true, choiceId: 'left' });
  finish();
  expect(set(root, { ...line, stepId: 'choice' })).toBe(false);
  expect(root).not.toHaveTextContent('new question');
});

for (const mode of ['compact','full'] as const) {
  it(mode + ' finishes a real stop requested before entering local practice', async () => {
    const idle = { type: 'life_surface', lanlan_name: 'A', revision: 'r1', mode: 'leisure',
      working: false, creation_enabled: true, creation_locked: false };
    const send = vi.fn((_view: LifeSnapshot, _action: LifeAction) => true);
    vi.stubGlobal('__nekoLifeSurface', idle);
    vi.stubGlobal('appWebSocket', { sendLifeAction: send });
    start(mode);
    for (const op of ['toggle', 'work', 'leisure']) fireEvent.click(find('[data-life-action="' + op + '"]'));
    const work = send.mock.calls[0][1];
    if (work.op !== 'work') throw new Error('Expected a work request');
    const preview = step('view');
    await ready('view');
    await preview;
    expect(root.querySelector('[data-life-action]')).toBeNull();
    act(() => {
      Reflect.set(window, '__nekoLifeSurface', { ...idle, revision: 'r2', op: 'work',
        mode: 'work', result: 'ok', work_request: work.work_request });
      window.dispatchEvent(new Event('neko:life-surface'));
    });
    expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r2' }), { op: 'leisure' });
    finish();
    expect(send.mock.calls.map(([, action]) => action.op)).toEqual(['work', 'leisure']);
  });

  it(mode + ' keeps the live studio out of practice and restores it on exit', async () => {
    vi.stubGlobal('__nekoLifeSurface', {
      type: 'life_surface', lanlan_name: 'A', revision: 'r1', mode: 'work',
      working: true, discover: false, creation_enabled: true, creation_locked: false,
      work: { key: 'a', kind: 'cover', title: 'Moon', complete: false, stage: 1 },
    });
    start(mode);
    const studio = () => root.querySelector('[data-life-action="toggle"]');
    expect(studio()).toBeInTheDocument();
    const preview = step('view');
    await ready('view');
    await preview;
    expect(studio()).toBeNull();
    finish();
    expect(studio()).toBeInTheDocument();
  });

  it(mode + ' presents live speech without changing the input, transcript or receipt', async () => {
    start(mode);
    fireEvent.change(find('.composer-input'), { target: { value: 'ordinary draft' } });
    const sent = step('send', { messages: demo });
    await ready('send');
    const input = find('textarea.composer-input') as HTMLTextAreaElement;
    const display = mode === 'compact' ? '.compact-chat-capsule-text' : '[data-message-id="yui-guide-practice-cue"]';
    cue('send', 'first cue');
    expect(find(display)).toHaveTextContent('first cue');
    if (mode === 'compact') expect(find('.compact-chat-speech')).toHaveAttribute('data-speech-position', 'inline');
    else expect(find('.message-list').lastElementChild).toBe(find(display));
    fireEvent.change(input, { target: { value: 'written here' } });
    input.setSelectionRange(2, 6);
    cue('send', 'second cue');
    expect(find(display)).toHaveTextContent('second cue');
    expect(find('textarea.composer-input')).toBe(input);
    expect(input).toHaveValue('written here');
    expect([input.selectionStart, input.selectionEnd]).toEqual([2, 6]);
    expect(root).not.toHaveTextContent('first cue');
    expect(root).toHaveTextContent('demo-1');
    if (mode === 'compact') expect(find('.compact-chat-speech')).toHaveAttribute('data-speech-position', 'ticker');
    cue('send', '');
    expect(root).not.toHaveTextContent('second cue');
    if (mode === 'compact') {
      expect(find('.compact-chat-speech-label')).not.toBeVisible();
      expect(find('.compact-chat-speech')).not.toHaveAttribute('data-speech-position', 'ticker');
    }
    cue('send', 'still speaking');
    if (mode === 'compact') {
      expect(find('.compact-chat-speech-label')).toBeVisible();
      expect(find('.compact-chat-speech')).toHaveAttribute('data-speech-position', 'ticker');
    }
    fireEvent.click(find('.send-button-circle[type=submit]'));
    const receipt = await sent;
    expect(receipt).toMatchObject({ ok: true, method: 'button' });
    expect(JSON.stringify(receipt)).not.toContain('written here');
    expect(root).toHaveTextContent('written here');
    cue('send', 'acknowledged');
    expect(find(display)).toHaveTextContent('acknowledged');
    if (mode === 'compact') expect(find('.compact-chat-speech')).toHaveAttribute('data-speech-position', 'inline');
    const view = step('view');
    await ready('view');
    await view;
    expect(root).toHaveTextContent('written here');
    expect(root).not.toHaveTextContent('acknowledged');
    // The ordinary avatar resumes publishing its tool state on close.
    expect(sideEffect).not.toHaveBeenCalled();
    finish();
    expect(find('.composer-input')).toHaveValue('ordinary draft');
    expect(root).not.toHaveTextContent('written here');
    expect(submit).not.toHaveBeenCalled();
  });

  it(mode + ' keeps drafts, local edits and choices isolated', async () => {
    start(mode);
    fireEvent.change(find('.composer-input'), {target:{value:'ordinary draft'}});
    const sent = step('send',{draft:'demo', expected:'edited', messages:demo});
    await ready('send');
    expect(find('.composer-input')).toHaveValue('demo');
    expect(find('.send-button-circle[type=submit]')).toHaveAccessibleName();
    expect(find('#react-chat-window-overlay')).toHaveAttribute('data-yui15-action','send');
    expect(find('.compact-export-history-avatar img, .avatar-image')).toHaveAttribute('src','/static/assets/ui/yui-lean.png');
    expect(root).not.toHaveTextContent('ordinary message');
    if (mode === 'full') expect(find('.composer-tool-btn--screenshot')).toBeDisabled();
    fireEvent.change(find('.composer-input'), {target:{value:'edited'}});
    if (mode === 'compact') fireEvent.click(find('.compact-input-tool-toggle'));
    else fireEvent.keyDown(find('.composer-input'), {key:'Enter'});
    expect(await sent).toMatchObject({ok:true,matched:true, method:mode==='compact'?'button':'enter'});
    expect(root).toHaveTextContent('edited');
    expect(find('#react-chat-window-overlay')).not.toHaveAttribute('data-yui15-action');
    const choice = step('choice',{choices});
    await ready('choice');
    fireEvent.click(find('.composer-galgame-option'));
    expect(await choice).toMatchObject({ok:true,choiceId:'left'});
    expect(sideEffect).not.toHaveBeenCalled();
    expect(submit).not.toHaveBeenCalled();
    finish();
    expect(find('.composer-input')).toHaveValue('ordinary draft');
    expect(root).not.toHaveTextContent('demo-1');
    if (mode === 'full') expect(root).toHaveTextContent('ordinary message');
    fireEvent.click(find('.send-button-circle[type=submit]'));
    expect(submit).toHaveBeenCalledTimes(1);
  });

  it(mode + ' uses the prop controls and preserves an early release', async () => {
    start(mode);
    const tools = step('tools');
    await ready('tools');
    fireEvent.click(find(mode==='compact'?'.compact-input-tool-toggle':'.composer-emoji-btn'));
    expect(await tools).toMatchObject({ok:true});
    const hold = step('lollipop');
    await ready('lollipop');
    expect(root.querySelector('.full-avatar-tool-settings-button')).toBeNull();
    const button = mode==='compact'?'[data-compact-tool-id=lollipop]':'[data-avatar-tool-id=lollipop]';
    await tool(button);
    expect(await hold).toMatchObject({ok:true});
    cue('lollipop', 'first bite');
    fireEvent.keyDown(window,{key:'Escape'});
    const drop = step('drop');
    await ready('drop');
    expect(await drop).toMatchObject({ok:true,method:'escape'});
    const open = step('inspiration',{choices});
    await ready('inspiration');
    await tool(mode==='compact'?'.compact-input-tool-item-galgame':'.composer-galgame-btn');
    expect(await open).toMatchObject({ok:true});
    expect(sideEffect).not.toHaveBeenCalled();
  });

  it(mode + ' previews only the two practice lines without downloading', async () => {
    start(mode);
    const button = find('#exportConversationButton');
    button.addEventListener('click',sideEffect);
    const result = step('export',{messages:demo});
    await ready('export');
    await tool(mode==='compact'?'.compact-input-tool-item-export':'#exportConversationButton');
    fireEvent.click(find('.compact-export-history-control'));
    cue('export', 'not part of this transcript');
    fireEvent.click(find('.compact-export-history-export'));
    expect(await result).toMatchObject({ok:true,method:'preview'});
    expect(find('.compact-export-preview-region')).toHaveTextContent('demo-1');
    expect(find('.compact-export-preview-region')).not.toHaveTextContent('not part of this transcript');
    expect(find('.compact-export-preview-region')).toHaveTextContent('17:59:50');
    expect(find('.compact-export-preview-region')).not.toHaveTextContent('ordinary message');
    expect(find('.compact-export-preview-action')).toBeDisabled();
    expect(sideEffect).not.toHaveBeenCalled();
  });
}

it('restores the focused ordinary selection after several steps without retaining practice text', async () => {
  start('compact');
  const before = find('.composer-input') as HTMLTextAreaElement;
  fireEvent.change(before, { target: { value: 'ordinary draft' } });
  act(() => before.focus());
  before.setSelectionRange(2, 7, 'backward');
  const send = step('send', { draft: 'demo', messages: demo });
  await ready('send');
  fireEvent.click(find('.compact-input-tool-toggle'));
  expect(await send).toMatchObject({ ok: true });
  const view = step('view');
  await ready('view');
  await view;
  expect(find('.compact-chat-surface-shell')).not.toHaveAttribute('data-compact-focused');
  expect(find('.compact-chat-capsule-text')).toHaveTextContent('Local practice');
  finish();
  const restored = find('.composer-input') as HTMLTextAreaElement;
  expect(restored).toHaveFocus();
  expect(restored).toHaveValue('ordinary draft');
  expect([restored.selectionStart, restored.selectionEnd, restored.selectionDirection]).toEqual([2, 7, 'backward']);
  expect(submit).not.toHaveBeenCalled();
});

it('restores the text synchronously without grabbing focus from a theater takeover', async () => {
  start('compact');
  const before = find('.composer-input') as HTMLTextAreaElement;
  fireEvent.change(before, { target: { value: 'ordinary draft' } });
  act(() => before.focus());
  before.setSelectionRange(1, 6);
  const pending = step('send', { draft: 'practice' });
  await ready('send');
  act(() => { window.dispatchEvent(new CustomEvent('neko:theater-before-draft')); });
  const restored = find('.composer-input') as HTMLTextAreaElement;
  expect(restored).toHaveValue('ordinary draft');
  expect(restored).not.toHaveFocus();
  expect(restored.selectionStart).toBe(restored.selectionEnd);
  expect(await pending).toMatchObject({ ok: false, reason: 'theater' });
  expect(submit).not.toHaveBeenCalled();
});

it('leaves empty compact history shut, keeps ordinary history private and avoids a dead export', async () => {
  start('compact');
  const view = step('view', { messages: [] });
  await ready('view');
  expect(await view).toMatchObject({ ok: true });
  expect(find('.compact-history-visibility-handle')).toBeDisabled();
  expect(find('.compact-history-visibility-handle')).toHaveAttribute('aria-expanded', 'false');
  expect(root.querySelector('.compact-export-history-anchor')).toBeNull();
  expect(find('.composer-input')).toHaveAttribute('placeholder', 'Local practice');
  expect(root).not.toHaveTextContent('ordinary message');
  const refused = step('export', { messages: [] });
  await act(async () => { await Promise.resolve(); });
  expect(await refused).toMatchObject({ ok: false, reason: 'unavailable' });
  expect(find('.compact-history-visibility-handle')).not.toBeDisabled();
});

it.each([true, false])('folds history only when it blocks the avatar target (covered %s)', async (covered) => {
  start('compact');
  const hold = step('lollipop', { messages: demo });
  await ready('lollipop');
  fireEvent.click(find('.compact-history-visibility-handle'));
  await tool('[data-compact-tool-id=lollipop]');
  expect(await hold).toMatchObject({ ok: true });
  const ring = document.createElement('div');
  ring.className = 'yui15-d01-ring';
  ring.getBoundingClientRect = () => new DOMRect(50, 100, 40, 40);
  document.body.appendChild(ring);
  const descriptor = Object.getOwnPropertyDescriptor(document, 'elementFromPoint');
  const hit = covered ? find('.compact-export-history-bubble') : document.body;
  const point = vi.fn(() => hit);
  Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: point });
  try {
    const drop = step('drop');
    await ready('drop');
    expect(point).toHaveBeenCalledWith(70, 120);
    expect(find('.compact-history-visibility-handle')).toHaveAttribute('aria-expanded', String(!covered));
    await tool('[data-compact-tool-id=lollipop]');
    expect(await drop).toMatchObject({ ok: true });
  } finally {
    if (descriptor) Object.defineProperty(document, 'elementFromPoint', descriptor);
    else Reflect.deleteProperty(document, 'elementFromPoint');
  }
});

it.each(['exit', 'compact', 'hidden', 'closed', 'theater', 'switched', 'switching', 'full', 'replaced'] as const)(
  'restores a web ball only for the original visible chat after practice (%s)', async (end) => {
    let mode = end === 'compact' ? 'compact' : 'minimized';
    let uid = 'synthetic-A';
    const overlay = find('#react-chat-window-overlay');
    overlay.hidden = end === 'hidden';
    const host = {
      getChatSurfaceMode: () => mode,
      setChatSurfaceMode: vi.fn((next: string) => { mode = next; }),
      openWindow: vi.fn(() => { mode = 'compact'; overlay.hidden = false; return { opened: true }; }),
      closeWindow: vi.fn(() => { overlay.hidden = true; }),
    };
    vi.stubGlobal('reactChatWindowHost', host);
    vi.stubGlobal('appChatAvatarState', { getIdentity: () => ({ uid }) });
    start('compact');
    const first = step('view', { messages: demo });
    await ready('view');
    expect(await first).toMatchObject({ ok: true });
    expect(mode).toBe('compact');
    const pending = step('send', { draft: 'practice only' });
    await ready('send');
    if (end === 'closed') overlay.hidden = true;
    if (end === 'switched') uid = 'synthetic-B';
    if (end === 'switching') vi.stubGlobal('appState', { isSwitchingCatgirl: true });
    if (end === 'replaced') vi.stubGlobal('reactChatWindowHost', { ...host });
    if (end === 'full') mode = 'full';
    if (end === 'theater') {
      act(() => { window.dispatchEvent(new CustomEvent('neko:theater-before-draft')); });
    }
    finish();
    expect(await pending).toMatchObject({ ok: false, reason: end === 'theater' ? 'theater' : 'cancelled' });
    if (end === 'exit') expect(host.setChatSurfaceMode).toHaveBeenCalledExactlyOnceWith('minimized');
    else expect(host.setChatSurfaceMode).not.toHaveBeenCalled();
    expect(overlay.hidden).toBe(end === 'hidden' || end === 'closed');
    expect(host.closeWindow).toHaveBeenCalledTimes(end === 'hidden' ? 1 : 0);
    expect(root).not.toHaveAttribute('data-yui15-practice');
    expect(submit).not.toHaveBeenCalled();
  },
);

it('finishes an in-flight desktop unfold when practice takes over the composer', async () => {
  const painted = vi.fn();
  const props = { ...regular, onCompactUnfoldPainted: painted };
  act(() => { mount(root, { ...props, chatSurfaceMode: 'minimized' }); });
  act(() => { mount(root, { ...props, chatSurfaceMode: 'compact' }); });
  const shell = find('.compact-chat-surface-shell');
  const ball = find('.compact-chat-minimize-ball');
  expect(shell).toHaveAttribute('data-compact-yarn-rolling');
  const pending = step('send', { draft: 'example' });
  await ready('send');
  expect(find('.compact-chat-minimize-ball')).toBe(ball);
  expect(ball).toBeDisabled();
  expect(ball).not.toHaveAttribute('data-compact-hit-region');
  await waitFor(() => expect(shell).not.toHaveAttribute('data-compact-yarn-rolling'), { timeout: 2600 });
  expect(shell).not.toHaveAttribute('data-compact-yarn-folded');
  expect(find('.compact-input-tool-toggle')).not.toHaveAttribute('inert');
  expect(painted).toHaveBeenCalledTimes(1);
  fireEvent.click(find('.compact-input-tool-toggle'));
  expect(await pending).toMatchObject({ ok: true });
  finish();
  expect(ball).toBeEnabled();
  expect(ball).toHaveAttribute('data-compact-hit-region', 'true');
  expect(submit).not.toHaveBeenCalled();
});

it('never submits the ordinary draft on a key release after closing practice',async () => {
  start('compact');
  fireEvent.change(find('.composer-input'), {target:{value:'ordinary draft'}});
  const pending = step('send',{draft:'example'});
  await ready('send');
  fireEvent.keyDown(find('.composer-input'),{key:'Enter'});
  finish();
  fireEvent.keyUp(find('.composer-input'),{key:'Enter'});
  expect(await pending).toMatchObject({ok:false,reason:'cancelled'});
  expect(find('.composer-input')).toHaveValue('ordinary draft');
  expect(submit).not.toHaveBeenCalled();
});

it('acknowledges an already visible full history without closing the overlay',async () => {
  start('full');
  const read = step('history',{messages:demo});
  await ready('history');
  expect(await read).toMatchObject({ok:true,method:'visible'});
  expect(root).toHaveTextContent('demo-1');
});

it('opens and folds practice history without persisting, then cancels a send',async () => {
  start('compact');
  const key = 'neko.reactChatWindow.compactExportHistoryOpen';
  const old = localStorage.getItem(key);
  for (const action of ['history','fold']) {
    const result = step(action,{messages:demo});
    await ready(action);
    fireEvent.click(find('.compact-history-visibility-handle'));
    expect(await result).toMatchObject({ok:true});
    expect(root.textContent?.includes('demo-1')).toBe(action==='history');
    expect(localStorage.getItem(key)).toBe(old);
  }
  const pending = step('send',{draft:'example',fixedDraft:true});
  await ready('send');
  expect(find('.composer-input')).toHaveAttribute('readonly');
  w.NekoYui15Chat.close('different');
  expect(find('.composer-input')).toHaveValue('example');
  finish();
  expect(await pending).toMatchObject({ok:false,reason:'cancelled'});
  expect(find('.composer-input')).toHaveValue('');
  expect(submit).not.toHaveBeenCalled();
});
