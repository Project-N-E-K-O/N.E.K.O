import { act, fireEvent, render, screen } from '@testing-library/react';
import type { LifeAction, LifeMemoryArticle, LifePlan, LifeSnapshot } from '@neko/shared-contracts';
import App, { COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS } from '../App';
import { COMPACT_TOOLBAR_STORAGE_KEY } from '../compact/toolbar/compactToolbarItems';
import type { ChatMessage } from '../message-schema';
import { LifeSurface } from './LifeSurface';

const base: LifeSnapshot = {
  type: 'life_surface', lanlan_name: 'A', revision: 'r1', mode: 'work', working: true, discover: false,
  work: { key: 'a', kind: 'cover', title: 'Moon', complete: false, stage: 1 },
  creation_enabled: true, creation_locked: false, can_compare: false, plan: null,
  reserved_for: null, reserved_title: null, can_reserve: true, can_reschedule: false, can_postpone: false,
  choices: null, latest_alias: null, latest_title: null,
};
const send = vi.fn((_view: LifeSnapshot, _action: LifeAction) => true);
const ops = () => send.mock.calls.map(([, action]) => action.op);
const button = (op: string) => document.querySelector<HTMLButtonElement>('[data-life-action="' + op + '"]')!;
const click = (op: string) => fireEvent.click(button(op));
function push(patch: Partial<LifeSnapshot> | null) {
  act(() => {
    Reflect.set(window, '__nekoLifeSurface', patch ? { ...base, ...patch } : null);
    window.dispatchEvent(new Event('neko:life-surface'));
  });
}

const story = { ...base, can_read_memory: true, work: { ...base.work!, kind: 'journal' as const,
  source_title: 'Blue hour', title: 'Rain', stage: 4, complete: true } };
const article = { title: 'Rain', created: '2026-12-25', text: '# Rain\n\n*Scene 01*\n\nOne quiet afternoon.\n\n## Another ending\n\nA different ending.',
  source_title: 'Blue hour', original_title: 'Dusk', source_image: 'data:image/svg+xml;base64,PHN2Zy8+' };
function lastMemoryId() {
  const action = send.mock.calls[send.mock.calls.length - 1][1];
  if (!('memory_request' in action)) throw new Error('Expected a correlated album read');
  return action.memory_request;
}
function deliver(memory_request: string, item: LifeMemoryArticle | null, role = 'A', revision = 'r1') {
  act(() => {
    window.dispatchEvent(new CustomEvent('neko:life-memory', {
      detail: { lanlan_name: role, revision, memory_request, article: item },
    }));
  });
}

const watched = new Map<Element, (visible: boolean) => void>();
beforeEach(() => {
  send.mockClear();
  vi.stubGlobal('appWebSocket', { sendLifeAction: send });
  vi.stubGlobal('IntersectionObserver', class {
    constructor(private readonly report: (entries: Partial<IntersectionObserverEntry>[]) => void) {}
    observe(element: Element) {
      this.tracked = (visible) => this.report([{ target: element, isIntersecting: visible, intersectionRatio: visible ? 1 : 0 }]);
      watched.set(element, this.tracked);
    }
    disconnect() {
      // Only release entries observed by this instance in tests with multiple controls.
      for (const [element, report] of watched) if (report === this.tracked) watched.delete(element);
    }
    private tracked?: (visible: boolean) => void;
    unobserve(element: Element) { watched.delete(element); }
  });
});
afterEach(() => {
  Reflect.deleteProperty(window, '__nekoLifeSurface');
  vi.unstubAllGlobals();
  watched.clear();
});

it.each(['compact', 'full'] as const)('mounts in %s only for the connected role, never changing the creation setting itself', mode => {
  render(<App chatSurfaceMode={mode} messages={[]} />);
  expect(button('toggle')).toBeNull();
  push({ work: null, working: false, creation_enabled: false });
  click('toggle');
  expect(button('enable')).toHaveAttribute('aria-checked', 'false');
  expect(button('choose_cover')).toBeNull();
  expect(send).not.toHaveBeenCalled();
  click('enable');
  expect(button('enable')).toHaveAttribute('aria-checked', 'false');
  push({ op: 'enable', result: 'ok', revision: 'r2' });
  expect(button('disable')).toHaveAttribute('aria-checked', 'true');
  click('choose_journal');
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r2' }), { op: 'choose_journal' });
  push({ result: 'stale', op: 'choose_journal' });
  expect(screen.getByText(/The work changed/)).toHaveAttribute('role', 'status');
  expect(ops()).toEqual(['enable', 'choose_journal']);
  push({ lanlan_name: 'B', creation_locked: true, creation_enabled: null, work: null });
  expect(button('toggle')).toHaveAttribute('aria-expanded', 'false');
  click('toggle');
  expect(screen.queryByRole('switch')).toBeNull();
  expect(screen.getByText('Disabled by the system')).toBeVisible();
  push({ lanlan_name: 'B', creation_locked: false, creation_enabled: null, work: null });
  expect(screen.queryByRole('switch')).toBeNull();
  expect(screen.getByText(/Unavailable/)).toBeVisible();
  expect(screen.queryByText('Moon')).toBeNull();
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(button('toggle')).toHaveFocus();
  push(null);
  expect(button('toggle')).toBeNull();
});

it.each(['compact', 'full'] as const)('reads a story and its original cover inside the %s studio, without a chat card', mode => {
  push(story);
  render(<App chatSurfaceMode={mode} messages={[]} />);
  expect(send).not.toHaveBeenCalled();
  click('toggle');
  expect(button('afternoons')).toHaveTextContent('Blue hour');
  expect(send).not.toHaveBeenCalled();
  click('afternoons');
  const tag = lastMemoryId();
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r1' }),
    { op: 'show_source', work_key: 'a', memory_request: tag });
  deliver(tag, article);
  push({ ...story, op: 'show_source', result: 'ok', memory_request: tag });
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
  expect(screen.getByText('A different ending.')).toBeVisible();
  expect(button('show_work')).toBeNull();
  click('view_source');
  expect(screen.getByAltText('Dusk')).toHaveAttribute('src', article.source_image);
  expect(screen.getByText('Blue hour')).toBeVisible();
  click('back_to_story');
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
  click('afternoons_back');
  expect(button('show_work')).toBeVisible();
  expect(ops()).toEqual(['show_source']);
  expect(document.querySelector('[data-message-id], [data-compact-export-history-message-id]')).toBeNull();
});

it('only requests the latest linked story on demand, with an explicit empty result', () => {
  push({});
  render(<LifeSurface messages={[]} />);
  click('toggle');
  expect(button('afternoons')).toBeNull();
  push({ can_read_memory: true });
  click('afternoons');
  const tag = lastMemoryId();
  expect(send).toHaveBeenCalledWith(expect.anything(), { op: 'show_source', memory_request: tag });
  deliver(tag, null);
  push({ can_read_memory: true, op: 'show_source', result: 'ok', memory_request: tag });
  expect(screen.getByText('No works in this collection yet.')).toBeVisible();
  expect(button('view_source')).toBeNull();
});

const desk = { ...story, can_browse_album: true };
const solo = { kind: 'journal', key: 'a1', title: 'Rain', text: 'A quiet morning.', created: '2026-12-25',
  position: 1, total: 3 } as const;
const linked = { ...article, kind: 'journal', key: 'b2', position: 2, total: 3, related_title: 'Tomorrow' } as const;
const painting = { kind: 'cover', key: 'c3', position: 3, total: 3, title: 'Tomorrow', created: '2026-12-26',
  image: article.source_image, related_title: 'Rain', text: 'The train made it home.' } as const;
function acceptPage(item: LifeMemoryArticle | null, memory_request = lastMemoryId()) {
  deliver(memory_request, item);
  push({ ...desk, op: 'show_source', result: 'ok', memory_request });
}

it.each(['compact', 'full'] as const)('can turn past an unreadable %s page without rendering unverified material', mode => {
  push(desk);
  render(<App chatSurfaceMode={mode} messages={[]} />);
  click('toggle');
  click('album');
  acceptPage(painting);
  click('album_prev');
  const missing = { kind: 'unavailable', key: 'missing', position: 2, total: 3 } as const;
  acceptPage(missing);
  const notice = screen.getByText('This page is temporarily unavailable.');
  expect(notice).toHaveFocus();
  expect(screen.getByText('Page 2 of 3')).toBeInTheDocument();
  for (const op of ['album_first', 'album_prev', 'album_next', 'album_last']) expect(button(op)).toBeEnabled();
  expect(screen.queryByText('Original story')).toBeNull();
  fireEvent.keyDown(notice, { key: 'ArrowLeft' });
  expect(send).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ album: 'prev', article_key: missing.key }));
  acceptPage(solo);
  expect(screen.getByText('A quiet morning.')).toBeVisible();
  click('album_next');
  acceptPage({ ...linked, ...missing });
  expect(screen.queryByText('One quiet afternoon.')).toBeNull();
  expect(document.querySelector('[data-life-afternoons] :is(img, time, h1)')).toBeNull();
  for (const op of ['view_source', 'album_related', 'album_zoom']) expect(button(op)).toBeNull();
  click('album_next');
  expect(send).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ album: 'next', article_key: missing.key }));
  acceptPage(painting);
  expect(screen.getByText(painting.text)).toBeVisible();
});

it('keeps the same page retryable on send failure or a temporary read error', () => {
  push(desk);
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click('album');
  acceptPage(painting);
  send.mockReturnValueOnce(false);
  click('album_prev');
  expect(screen.getByText(painting.text)).toBeVisible();
  click('album_prev');
  push({ ...desk, op: 'show_source', result: 'unavailable', memory_request: lastMemoryId() });
  expect(screen.getByText(painting.text)).toBeVisible();
  expect(screen.queryByText('This page is temporarily unavailable.')).toBeNull();
  click('album_prev');
  expect(send).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ article_key: painting.key }));
  acceptPage(linked);
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
});

it.each(['compact', 'full'] as const)('pages through finished %s works without losing the current story', mode => {
  push(desk);
  render(<App chatSurfaceMode={mode} messages={[]} />);
  click('toggle');
  expect(button('afternoons')).toHaveTextContent('Current work');
  expect(send).not.toHaveBeenCalled();
  click('album');
  expect(send).toHaveBeenLastCalledWith(expect.anything(), { op: 'show_source', memory_request: lastMemoryId(), album: 'last' });
  acceptPage(painting);
  expect(screen.getByAltText('Tomorrow')).toHaveAttribute('src', painting.image);
  expect(button('album_related')).toHaveTextContent('Earlier story');
  expect(button('album_last')).toBeDisabled();
  expect(button('album_next')).toBeDisabled();
  click('album_first');
  expect(send).toHaveBeenLastCalledWith(expect.anything(), { op: 'show_source', memory_request: lastMemoryId(), album: 'first' });
  acceptPage(solo);
  expect(screen.getByText('Original story')).toBeVisible();
  expect(screen.getByText('A quiet morning.')).toBeVisible();
  expect(button('view_source')).toBeNull();
  expect(button('album_related')).toBeNull();
  expect(button('album_prev')).toBeDisabled();
  expect(button('album_first')).toBeDisabled();
  const reader = screen.getByRole('region', { name: 'Rain' });
  expect(reader).toHaveFocus();
  fireEvent.keyDown(reader, { key: 'ArrowLeft' });
  fireEvent.keyDown(reader, { key: 'ArrowRight', ctrlKey: true });
  expect(ops()).toHaveLength(2);
  fireEvent.keyDown(reader, { key: 'ArrowRight' });
  expect(button('album_next')).toBeDisabled();
  expect(send).toHaveBeenLastCalledWith(expect.anything(), {
    op: 'show_source', memory_request: lastMemoryId(), album: 'next', article_key: solo.key,
  });
  acceptPage(linked);
  expect(screen.getByText('Page 2 of 3')).toBeInTheDocument();
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
  expect(button('album_related')).toHaveTextContent('Follow-up illustration');
  click('view_source');
  expect(screen.getByText('Our title')).toBeVisible();
  expect(screen.getByText('Original title · Dusk')).toBeVisible();
  click('back_to_story');
  expect(ops()).toHaveLength(3);
  click('album_related');
  expect(send).toHaveBeenLastCalledWith(expect.anything(), {
    op: 'show_source', memory_request: lastMemoryId(), album: 'related', article_key: linked.key,
  });
  acceptPage(painting);
  click('album_related');
  expect(send).toHaveBeenLastCalledWith(expect.anything(), {
    op: 'show_source', memory_request: lastMemoryId(), album: 'related', article_key: painting.key,
  });
  acceptPage(linked);
  fireEvent.keyDown(screen.getByRole('region', { name: 'Rain' }), { key: 'ArrowLeft' });
  expect(send).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ album: 'prev', article_key: linked.key }));
  acceptPage(solo);
  click('album_last');
  acceptPage(painting);
  click('afternoons_back');
  expect(button('album')).toHaveFocus();
  click('afternoons');
  expect(send).toHaveBeenLastCalledWith(expect.anything(), { op: 'show_source', memory_request: lastMemoryId(), work_key: 'a' });
  acceptPage(article);
  expect(button('album_next')).toBeNull();
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
  expect(document.querySelector('[data-message-id], [data-compact-export-history-message-id]')).toBeNull();
});

it.each(['compact', 'full'] as const)('keeps the %s album in place through an unrelated draft stage', mode => {
  const cover = { ...desk, work: { ...base.work!, stage: 1 } };
  push(cover);
  render(<App chatSurfaceMode={mode} messages={[]} />);
  click('toggle');
  click('album');
  const id = lastMemoryId();
  deliver(id, { ...linked, total: 5 });
  push({ ...cover, op: 'show_source', result: 'ok', memory_request: id });
  const page = screen.getByRole('region', { name: 'Rain' });
  page.scrollTop = 87;

  const later = { ...cover, revision: 'r2', work: { ...cover.work, stage: 2 } };
  push({ ...later, album_continues: true });
  push(later); // The server only marks the transition, not subsequent updates.
  expect(screen.queryByText('Page 2 of 5')).toBeInTheDocument();
  expect(screen.getByRole('region', { name: 'Rain' })).toBe(page);
  expect(page.scrollTop).toBe(87);
  expect(ops()).toEqual(['show_source']);
  click('album_next');
  const next = lastMemoryId();
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r2' }),
    { op: 'show_source', album: 'next', article_key: linked.key, memory_request: next });
  deliver(next, { ...painting, total: 5 }, 'A', 'r2');
  push({ ...later, op: 'show_source', result: 'ok', memory_request: next });
  expect(screen.getByText('Page 3 of 5')).toBeInTheDocument();
});

it('preserves the cover and zoom state of a retained page, never its draft preview or a late read', () => {
  const initial = { ...desk, work: { ...story.work, complete: false, stage: 1 } };
  const progress = { ...initial, revision: 'r2', album_continues: true, work: { ...initial.work, stage: 2 } };
  push(initial);
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click('album');
  const id = lastMemoryId();
  deliver(id, linked);
  push({ ...initial, op: 'show_source', result: 'ok', memory_request: id });
  click('view_source');
  click('album_zoom');
  push(progress);
  expect(button('album_zoom')).toHaveAttribute('aria-expanded', 'true');
  click('album_zoom');
  click('back_to_story');
  click('album_next');
  const late = lastMemoryId();
  push({ ...progress, revision: 'r3', work: { ...initial.work, stage: 3 } });
  deliver(late, painting, 'A', 'r2');
  push({ ...progress, revision: 'r3', op: 'show_source', result: 'ok', memory_request: late });
  expect(screen.queryByText(painting.text)).toBeNull();

  push(initial);
  click('afternoons');
  const preview = lastMemoryId();
  deliver(preview, article);
  push({ ...initial, op: 'show_source', result: 'ok', memory_request: preview });
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
  push(progress);
  expect(screen.queryByText('One quiet afternoon.')).toBeNull();
});

it.each([
  { revision: 'r2' },
  { revision: 'r2', album_continues: true, work: { ...story.work, complete: false, key: 'other' } },
  { revision: 'r2', album_continues: true, work: { ...story.work, complete: false, source_title: 'Changed' } },
  { revision: 'r2', album_continues: true, creation_enabled: false },
  { revision: 'r2', album_continues: true, lanlan_name: 'B' },
])('drops a changed or unconfirmed album context %j', patch => {
  const initial = { ...desk, work: { ...story.work, complete: false } };
  push(initial);
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click('album');
  const id = lastMemoryId();
  deliver(id, linked);
  push({ ...initial, op: 'show_source', result: 'ok', memory_request: id });
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
  push({ ...initial, ...patch });
  expect(screen.queryByText('One quiet afternoon.')).toBeNull();
});

it('reads the illustration ending and magnifies the same artwork locally without turning a page', () => {
  push(desk);
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click('album');
  acceptPage(painting);
  expect(screen.getByText(painting.text)).toBeVisible();
  const print = screen.getByAltText(painting.title);
  fireEvent.click(print);
  const zoom = button('album_zoom');
  expect(zoom).toHaveAccessibleName('Zoom out');
  expect(zoom).toHaveAttribute('aria-expanded', 'true');
  fireEvent.keyDown(zoom, { key: 'ArrowLeft' });
  fireEvent.keyDown(zoom, { key: 'Escape' });
  expect(button('toggle')).toHaveAttribute('aria-expanded', 'true');
  expect(zoom).toHaveAccessibleName('Zoom in');
  expect(screen.getByAltText(painting.title)).toBe(print);
  expect(ops()).toEqual(['show_source']);
  click('album_related');
  acceptPage(linked);
  click('view_source');
  fireEvent.click(screen.getByAltText(article.original_title));
  expect(button('album_zoom')).toHaveAttribute('aria-expanded', 'true');
  click('album_zoom');
  click('back_to_story');
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
  expect(ops()).toEqual(['show_source', 'show_source']);
});

it('rejects late page turns after returning, closing or losing the album, even with the same work', () => {
  push(desk);
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click('album');
  acceptPage(painting);
  click('album_prev');
  const first = lastMemoryId();
  click('afternoons_back');
  click('album');
  const second = lastMemoryId();
  acceptPage(linked, first);
  expect(screen.queryByText('One quiet afternoon.')).toBeNull();
  acceptPage(painting, second);
  click('album_related');
  const third = lastMemoryId();
  click('close');
  acceptPage(linked, third);
  click('toggle');
  expect(button('album')).toBeEnabled();
  click('album');
  acceptPage(linked);
  click('album_first');
  const fourth = lastMemoryId();
  push({ ...desk, can_browse_album: false });
  expect(button('album')).toBeNull();
  expect(button('afternoons')).toBeEnabled();
  acceptPage(solo, fourth);
  expect(screen.queryByText('A quiet morning.')).toBeNull();
  expect(button('album')).toBeEnabled();
});

it('discards a previous album request on close, visit, role change or revision change', () => {
  push(story);
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click('afternoons');
  const first = lastMemoryId();
  click('close');
  click('toggle');
  click('afternoons');
  const second = lastMemoryId();
  expect(first).not.toBe(second);
  deliver(first, article);
  push({ ...story, op: 'show_source', result: 'ok', memory_request: first });
  expect(screen.queryByText('One quiet afternoon.')).toBeNull();
  deliver(second, article, 'B');
  push({ ...story, op: 'show_source', result: 'ok', memory_request: second });
  expect(screen.queryByText('One quiet afternoon.')).toBeNull();
  click('afternoons');
  const third = lastMemoryId();
  deliver(third, article);
  push({ ...story, op: 'show_source', result: 'ok', memory_request: third });
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
  push({ ...story, revision: 'r2' });
  expect(screen.queryByText('One quiet afternoon.')).toBeNull();
  push(story);
  click('afternoons');
  const fourth = lastMemoryId();
  act(() => { window.dispatchEvent(new CustomEvent('neko-visit-status-change', { detail: { active: true } })); });
  deliver(fourth, article);
  push({ ...story, op: 'show_source', result: 'ok', memory_request: fourth });
  expect(screen.queryByText('One quiet afternoon.')).toBeNull();
  expect(button('toggle')).toHaveAttribute('aria-expanded', 'false');
});

it('returns a cancelled request to the host and drops withdrawn or replaced sources', () => {
  const cancel = vi.fn();
  window.addEventListener('neko:life-memory-closed', cancel);
  try {
    push(story);
    render(<LifeSurface messages={[]} />);
    click('toggle');
    click('afternoons');
    const pending = lastMemoryId();
    click('close');
    expect(cancel).toHaveBeenCalledWith(expect.objectContaining({ detail: { memory_request: pending } }));
    click('toggle');
    click('afternoons');
    const active = lastMemoryId();
    deliver(active, article);
    push({ ...story, op: 'show_source', result: 'ok', memory_request: active });
    expect(screen.getByText('One quiet afternoon.')).toBeVisible();
    push({ ...story, work: { ...story.work, source_title: undefined } });
    expect(screen.queryByText('One quiet afternoon.')).toBeNull();
    expect(cancel).toHaveBeenCalledTimes(1);
  } finally {
    window.removeEventListener('neko:life-memory-closed', cancel);
  }
});

it('cancels a folded reader without letting a late story replace a new one', () => {
  const closed = vi.fn();
  window.addEventListener('neko:life-memory-closed', closed);
  try {
    push(story);
    const { rerender } = render(<App chatSurfaceMode="compact" messages={[]} />);
    click('toggle');
    click('afternoons');
    const first = lastMemoryId();
    rerender(<App chatSurfaceMode="minimized" messages={[]} />);
    expect(closed).toHaveBeenCalledWith(expect.objectContaining({ detail: { memory_request: first } }));
    rerender(<App chatSurfaceMode="full" messages={[]} />);
    click('toggle');
    click('afternoons');
    const second = lastMemoryId();
    expect(second).not.toBe(first);
    deliver(first, article);
    push({ ...story, op: 'show_source', result: 'ok', memory_request: first });
    expect(screen.queryByText('One quiet afternoon.')).toBeNull();
    deliver(second, article);
    push({ ...story, op: 'show_source', result: 'ok', memory_request: second });
    expect(screen.getByText('One quiet afternoon.')).toBeVisible();
    expect(closed).toHaveBeenCalledTimes(1);
  } finally {
    window.removeEventListener('neko:life-memory-closed', closed);
  }
});

it('discards a pending read across opening and allows a fresh story after the draft settles', () => {
  push(story);
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click('afternoons');
  const stale = lastMemoryId();
  push({ ...story, opening: 'pending', working: false });
  expect(button('afternoons')).toBeNull();
  expect(button('leisure')).toBeEnabled();
  deliver(stale, article);
  push({ ...story, op: 'show_source', result: 'ok', memory_request: stale });
  expect(screen.queryByText('One quiet afternoon.')).toBeNull();
  click('afternoons');
  const current = lastMemoryId();
  deliver(current, article);
  push({ ...story, op: 'show_source', result: 'ok', memory_request: current });
  expect(screen.getByText('One quiet afternoon.')).toBeVisible();
  expect(ops()).toEqual(['show_source', 'show_source']);
});

it.each(['compact', 'full'] as const)('keeps %s interruptible before and after a slow work receipt', mode => {
  push({ mode: 'leisure', working: false, work: null });
  render(<App chatSurfaceMode={mode} messages={[]} />);
  click('toggle');
  click('work');
  expect(button('toggle')).toHaveTextContent('Preparing');
  expect(screen.getByText('Preparing', { selector: '[role="status"]' })).toBeVisible();
  expect(button('leisure')).toBeEnabled();
  expect(button('disable')).toBeEnabled();
  click('leisure');
  push({ op: 'sync', result: 'ok', revision: 'other', working: false });
  expect(ops()).toEqual(['work']);
  const preparing = { revision: 'r2', working: false, opening: 'pending', op: 'work', result: 'ok' } as const;
  push(preparing);
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r2' }), { op: 'leisure' });
  push(preparing);
  push({ revision: 'started' });
  expect(screen.queryByText(/Creating/)).toBeNull();
  push({ revision: 'r3', mode: 'leisure', working: false, op: 'leisure', result: 'ok' });
  expect(button('work')).toBeEnabled();
  expect(screen.queryByText(/Preparing/)).toBeNull();
  expect(ops()).toEqual(['work', 'leisure']);

  click('work');
  push({ ...preparing, revision: 'r4' });
  expect(screen.getByText('Preparing', { selector: '[role="status"]' })).toBeVisible();
  expect(button('leisure')).toBeEnabled();
  expect(button('disable')).toBeEnabled();
  click('disable');
  expect(button('disable')).toHaveAttribute('aria-checked', 'true');
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r4' }), { op: 'disable' });
  push({ revision: 'r5', working: false, op: 'disable', result: 'ok', creation_enabled: false });
  expect(button('enable')).toBeEnabled();
  expect(screen.queryByText(/Preparing/)).toBeNull();
  expect(ops()).toEqual(['work', 'leisure', 'work', 'disable']);
});

it.each(['leisure', 'disable'] as const)('honors early %s if work was entered but opening needs a retry', op => {
  push({ mode: 'leisure', working: false });
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click('work');
  click(op);
  push({ revision: 'r2', working: false, op: 'work', result: 'unavailable' });
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r2' }), { op });
  push({ revision: 'r3' });
  expect(screen.queryByText(/Creating|Unavailable/)).toBeNull();
  push({ revision: 'r4', op, result: 'ok', working: false, mode: op === 'leisure' ? 'leisure' : 'work',
    creation_enabled: op !== 'disable' });
  expect(screen.queryByText(/Preparing|Unavailable/)).toBeNull();
  expect(ops()).toEqual(['work', op]);
});

function stoppedBy(op: 'leisure' | 'disable'): Partial<LifeSnapshot> {
  return { working: false, mode: op === 'leisure' ? 'leisure' : 'work', creation_enabled: op !== 'disable' };
}

describe.each([
  ['leisure', 'queued'], ['disable', 'queued'], ['leisure', 'direct'], ['disable', 'direct'],
] as const)('%s during opening (%s)', (op, timing) => {
  const stopped = { ...stoppedBy(op), revision: 'stopped', work: null };
  beforeEach(() => {
    push({ mode: 'leisure', working: false, work: null });
    render(<LifeSurface messages={[]} />);
    click('toggle');
    click('work');
    if (timing === 'queued') click(op);
    push({ op: 'work', result: 'ok', revision: 'r2', working: false, work: null, opening: 'pending' });
    if (timing === 'direct') click(op);
    expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r2' }), { op });
  });

  it('accepts the confirmed stop when only the withdrawn opening is slow to settle', () => {
    push({ ...stopped, op, result: 'ok' });
    expect(button(op === 'leisure' ? 'work' : 'enable')).toBeEnabled();
    expect(screen.queryByText(/Preparing|Unavailable/)).toBeNull();
    push(stopped);
    expect(screen.queryByText(/Unavailable/)).toBeNull();
    expect(ops()).toEqual(['work', op]);
  });

  it.each([true, false])('reports unsaved work even after the mode changed (start update delivered: %s)', delivered => {
    // The clock can start before the host receives the stop. Its progress
    // push may arrive separately or be coalesced into the stop receipt.
    if (delivered) push({ revision: 'started', working: true });
    push({ ...stopped, op, result: 'unavailable' });
    expect(screen.getByText(/Unavailable/)).toBeVisible();
    expect(button(op === 'leisure' ? 'work' : 'enable')).toBeEnabled();
    expect(ops()).toEqual(['work', op]);
  });
});

it.each(['leisure', 'disable'] as const)('keeps real %s errors, including credit after a confirmed start', op => {
  const opening = { working: false, work: null, opening: 'pending' } as const;
  const stopped = { ...stoppedBy(op), op, revision: 'r2' };
  push(opening);
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click(op);
  push({ ...opening, op, result: 'unavailable' });
  expect(screen.getByText(/Unavailable/)).toBeVisible();
  click(op);
  push({ ...stopped, result: 'stale' });
  expect(screen.getByText(/The work changed/)).toBeVisible();
  push({});
  click(op);
  push({ ...stopped, result: 'unavailable' });
  expect(screen.getByText(/Unavailable/)).toBeVisible();

  // Even a queued stop may reach a draft that has already started.
  push({ mode: 'leisure', working: false });
  click('work');
  click(op);
  push({ op: 'work', result: 'ok', revision: 'started' });
  push({ ...stopped, result: 'unavailable' });
  expect(screen.getByText(/Unavailable/)).toBeVisible();
  expect(ops()).toEqual([op, op, op, 'work', op]);
});

it.each(['disable', 'leisure'] as const)('keeps a queued %s across a late original receipt', stop => {
  vi.useFakeTimers();
  try {
    const idle = { mode: 'leisure', working: false } as const;
    const history = vi.fn();
    push(idle);
    render(<LifeSurface messages={[]} openHistory={history} />);
    click('toggle');
    click('show_work');
    act(() => vi.advanceTimersByTime(15_001));
    click('work');
    click(stop);
    push({ ...idle, op: 'show_work', request_id: 'expired', result: 'ok' });
    expect(history).not.toHaveBeenCalled();
    expect(ops()).toEqual(['show_work', 'work']);
    expect(button('toggle')).toHaveTextContent('Preparing');
    const entered = { revision: 'r2', op: 'work', result: 'ok' } as const;
    push(entered);
    push(entered);
    expect(ops()).toEqual(['show_work', 'work', stop]);
    expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r2' }), { op: stop });
  } finally {
    vi.useRealTimers();
  }
});

it.each(['leisure', 'disable'] as const)('delivers a queued %s once while the chat is minimized', stop => {
  push({ mode: 'leisure', working: false });
  const { rerender } = render(<App chatSurfaceMode="compact" messages={[]} />);
  click('toggle');
  click('work');
  click(stop);
  const action = send.mock.calls[0][1];
  if (action.op !== 'work') throw new Error('expected work');
  rerender(<App chatSurfaceMode="minimized" messages={[]} />);
  expect(button('toggle')).toBeNull();
  const reply = { op: 'work', result: 'ok', revision: 'r2', work_request: action.work_request } as const;
  push({ ...reply, work_request: 'other' });
  expect(ops()).toEqual(['work']);
  push(reply);
  expect(ops()).toEqual(['work', stop]);
  rerender(<App chatSurfaceMode="full" messages={[]} />);
  push(reply);
  expect(ops()).toEqual(['work', stop]);
});

it.each(['disconnect', 'timeout', 'role change'])('drops the queued stop on %s while minimized', reason => {
  vi.useFakeTimers();
  try {
    push({ mode: 'leisure', working: false });
    const { rerender } = render(<App chatSurfaceMode="compact" messages={[]} />);
    click('toggle');
    click('work');
    click('disable');
    rerender(<App chatSurfaceMode="minimized" messages={[]} />);
    if (reason === 'timeout') act(() => { vi.advanceTimersByTime(15001); });
    act(() => {
      if (reason === 'disconnect') push(null);
      if (reason === 'role change') push({ lanlan_name: 'B' });
      push({ op: 'work', result: 'ok', revision: 'r2' });
    });
    rerender(<App chatSurfaceMode="full" messages={[]} />);
    expect(ops()).toEqual(['work']);
  } finally {
    vi.useRealTimers();
  }
});

it('waits for the retried work receipt instead of interrupting on the expired one', () => {
  vi.useFakeTimers();
  try {
    push({ mode: 'leisure', working: false });
    render(<LifeSurface messages={[]} />);
    click('toggle');
    click('work');
    act(() => vi.advanceTimersByTime(15_001));
    click('work');
    click('disable');
    const workIds = send.mock.calls.map(([, action]) => action.op === 'work' ? action.work_request : undefined);
    push({ revision: 'expired', op: 'work', result: 'ok', work_request: workIds[0] });
    push({ revision: 'expired', op: 'work', result: 'stale', work_request: workIds[0] });
    push({ revision: 'other', op: 'leisure', mode: 'leisure', result: 'ok' });
    expect(ops()).toEqual(['work', 'work']);
    expect(workIds[0]).toMatch(/^[a-zA-Z0-9_-]{1,64}$/);
    expect(workIds[1]).not.toEqual(workIds[0]);
    push({ revision: 'current', op: 'work', result: 'ok', work_request: workIds[1] });
    expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'current' }), { op: 'disable' });
    expect(ops()).toEqual(['work', 'work', 'disable']);
  } finally {
    vi.useRealTimers();
  }
});

it('rejects the current stale receipt and never reuses a work id on a new page', () => {
  render(<LifeSurface messages={[]} />);
  const start = () => {
    push({ mode: 'leisure', working: false });
    click('toggle');
    click('work');
    click('disable');
    const action = send.mock.calls[send.mock.calls.length - 1][1];
    return action.op === 'work' ? action.work_request : undefined;
  };
  const first = start();
  push(null);
  const second = start();
  expect(first).not.toEqual(second);
  push({ revision: 'old', op: 'work', result: 'ok', work_request: first });
  push({ revision: 'new', op: 'work', result: 'stale', work_request: second });
  expect(screen.getByRole('status')).toHaveTextContent(/The work changed/);
  expect(ops()).toEqual(['work', 'work']);
});

it('allows manual exit but never guesses which untagged work attempt succeeded after timeout', () => {
  vi.useFakeTimers();
  try {
    push({ mode: 'leisure', working: false });
    render(<LifeSurface messages={[]} />);
    click('toggle');
    click('work');
    act(() => vi.advanceTimersByTime(15_001));
    click('work');
    click('disable');
    push({ op: 'work', result: 'ok', revision: 'unknown' });
    expect(ops()).toEqual(['work', 'work']);
    click('leisure');
    expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'unknown' }), { op: 'leisure' });
  } finally {
    vi.useRealTimers();
  }
});

it('allows the next untagged work interruption after a confirmed retry and exit', () => {
  vi.useFakeTimers();
  try {
    push({ mode: 'leisure', working: false });
    render(<LifeSurface messages={[]} />);
    click('toggle');
    click('work');
    act(() => vi.advanceTimersByTime(15_001));
    click('work');
    push({ op: 'work', result: 'ok', revision: 'started' });
    click('leisure');
    push({ op: 'leisure', mode: 'leisure', working: false, result: 'ok', revision: 'stopped' });
    click('work');
    click('disable');
    push({ op: 'work', result: 'ok', revision: 'new-start' });
    expect(ops()).toEqual(['work', 'work', 'leisure', 'work', 'disable']);
  } finally {
    vi.useRealTimers();
  }
});

it('does not replay an expired work interruption when its own receipt arrives late', () => {
  vi.useFakeTimers();
  try {
    push({ mode: 'leisure', working: false });
    render(<LifeSurface messages={[]} />);
    click('toggle');
    click('work');
    click('disable');
    act(() => vi.advanceTimersByTime(15_001));
    push({ op: 'work', result: 'ok', revision: 'late' });
    expect(ops()).toEqual(['work']);
    expect(button('leisure')).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});

it('uses the actual opening outcome, including failure and a pause with no creation', () => {
  push({ mode: 'leisure', working: false, work: null });
  render(<LifeSurface messages={[]} />);
  click('toggle');
  click('work');
  push({ working: false, work: null, revision: 'r2', op: 'work', result: 'unavailable' });
  expect(screen.getByRole('status')).toHaveTextContent(/Unavailable/);
  push({ working: false, opening: 'pending', work: null });
  expect(screen.getByRole('status')).toHaveTextContent('Preparing');
  expect(screen.queryByText(/No draft yet/)).toBeNull();
  push({ working: false, opening: 'failed' });
  expect(screen.getByRole('status')).toHaveTextContent(/Unavailable/);
  expect(button('leisure')).toBeEnabled();
  push({ working: false });
  expect(screen.queryByRole('status')).toBeNull();
  expect(screen.getByText(/Paused/)).toBeVisible();
  push({ working: false, opening: 'pending' });
  push({ revision: 'started' });
  expect(screen.getByText(/Creating/)).toBeVisible();
  expect(screen.queryByText(/Preparing/)).toBeNull();
  expect(ops()).toEqual(['work']);
});

it('only forwards an early disable on a matching work receipt for the same mounted role', () => {
  render(<LifeSurface messages={[]} />);
  const start = () => {
    push({ mode: 'leisure', working: false });
    if (button('toggle').getAttribute('aria-expanded') === 'false') click('toggle');
    click('work');
    click('disable');
  };
  const opened = { op: 'work', result: 'ok', revision: 'r2' } as const;
  start();
  push({ ...opened, result: 'stale' });
  push(opened);
  start();
  push({ ...opened, revision: 'r1', result: 'unavailable' });
  start();
  push({ ...opened, mode: 'leisure', result: 'unavailable' });
  start();
  push({ creation_enabled: false, working: false });
  push(opened);
  start();
  push({ ...opened, op: 'leisure', mode: 'leisure' });
  push(opened);
  start();
  push({ ...opened, lanlan_name: 'B' });
  start();
  push(null);
  push(opened);
  start();
  push(opened);
  push(opened);
  expect(ops().filter(op => op !== 'work')).toEqual(['disable']);
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r2' }), { op: 'disable' });
});

it('retires compact hit regions after the studio disappears without clearing a replacement', () => {
  const event = 'neko:compact-interaction-geometry-refresh';
  const samples: string[][] = [];
  const collect = () => samples.push(Array.from(
    document.querySelectorAll<HTMLElement>('[data-compact-geometry-item]'),
    node => node.dataset.compactGeometryItem!,
  ));
  vi.useFakeTimers();
  window.addEventListener(event, collect);
  try {
    const { unmount } = render(<LifeSurface messages={[]} openHistory={vi.fn()} />);
    push({});
    click('toggle');
    push({ revision: 'r2' });
    act(() => vi.advanceTimersToNextFrame());
    expect(samples.splice(0)).toEqual([['lifeStudio'], ['lifeStudio', 'lifePanel'], ['lifeStudio', 'lifePanel']]);
    push(null);
    act(() => vi.advanceTimersToNextFrame());
    expect(samples.splice(0)).toEqual([[]]);
    push({});
    click('toggle');
    push({ lanlan_name: 'B' });
    act(() => vi.advanceTimersToNextFrame());
    expect(samples.splice(0)).toEqual([['lifeStudio'], ['lifeStudio', 'lifePanel'], ['lifeStudio']]);
    unmount();
    act(() => vi.advanceTimersToNextFrame());
    expect(samples.splice(0)).toEqual([[]]);
    const full = render(<LifeSurface messages={[]} />);
    click('toggle');
    full.unmount();
    act(() => vi.advanceTimersToNextFrame());
    expect(samples).toEqual([]);
  } finally {
    window.removeEventListener(event, collect);
    vi.useRealTimers();
  }
});

it.each(['compact', 'full'] as const)('waits for the actual %s draft or rest before offering draft actions', mode => {
  const rest = { ...archived, working: false, activity: {
    state: 'resting', mood: 'tired', next: 'journal', resumable: [],
  } } satisfies Partial<LifeSnapshot>;
  push({ ...rest, mode: 'leisure' });
  render(<App chatSurfaceMode={mode} messages={[]} />);
  click('toggle');
  click('work');
  push({ ...rest, revision: 'r2', op: 'work', result: 'ok', opening: 'pending' });
  expect(button('toggle')).toHaveTextContent('Preparing');
  expect(button('leisure')).toBeEnabled();
  expect(button('feedback_options')).toBeNull();
  expect(button('archive')).toBeNull();
  expect(screen.queryByText(/tired/i)).toBeNull();
  push({ ...rest, revision: 'r3' });
  expect(button('toggle')).toHaveTextContent('On a break');
  expect(button('choose_cover')).toHaveTextContent('Reopen cover draft');
  expect(button('feedback_options')).toBeEnabled();
  expect(button('archive')).toBeEnabled();
  expect(ops()).toEqual(['work']);
});

it('shows rest quietly and lets the user resume a current draft even when nothing was shelved', () => {
  push({ working: false, activity: { state: 'resting', mood: 'tired', next: 'journal', resumable: [], reason: 'fatigue' } });
  render(<LifeSurface messages={[]} />);
  expect(button('toggle')).toHaveTextContent('On a break');
  expect(document.querySelector('[data-life-panel]')).toBeNull();
  click('toggle');
  expect(screen.getByText(/tired/i)).toBeVisible();
  expect(screen.getByText(/work on this story/i)).toBeVisible();
  expect(button('choose_cover')).toHaveTextContent('Reopen cover draft');
  expect(button('choose_journal')).toBeVisible();
  expect(button('feedback_options')).toBeNull();
  expect(send).not.toHaveBeenCalled();
  click('choose_cover');
  expect(ops()).toEqual(['choose_cover']);
  push({ revision: 'r2', op: 'choose_cover', result: 'ok',
    activity: { state: 'creating', mood: 'hopeful', next: null, resumable: [] } });
  expect(button('choose_cover')).toBeNull();
  expect(button('toggle')).not.toHaveTextContent('On a break');
});

it('keeps an earlier change of direction separate from what is being made now', () => {
  push({ activity: { state: 'shelved', next: 'cover', reason: 'set_aside', resumable: ['journal'] } });
  render(<LifeSurface messages={[]} />);
  click('toggle');
  expect(screen.getByText(/Creating/)).toBeVisible();
  expect(screen.getByText(/on hold/)).toBeVisible();
  expect(button('choose_journal')).toHaveTextContent('Reopen story draft');
  push({ activity: { state: 'switched', next: 'cover', reason: 'variety', resumable: ['journal'] } });
  expect(screen.getByText('Trying a new direction')).toBeVisible();
  expect(screen.queryByText(/I started a new draft/)).toBeNull();
  push({ can_browse_archive: true, activity: { state: 'creating', next: 'cover', reason: 'fresh_start', resumable: [] } });
  expect(screen.getByText(/I started a new draft/)).toBeVisible();
  expect(button('archive')).toBeVisible();
  expect(button('choose_cover')).toBeNull();
  push({ working: false, work: { ...base.work!, complete: true },
    activity: { state: null, next: null, reason: 'finished', resumable: ['journal'] } });
  expect(screen.getByText(/haven’t picked the next one/)).toBeVisible();
  expect(screen.queryByText(/break/)).toBeNull();
  push({ working: false, work: { ...base.work!, complete: true },
    activity: { state: null, next: 'cover', reason: 'naming_due', resumable: [] } });
  expect(screen.getByText(/pick the title together/)).toBeVisible();
  expect(screen.queryByText(/work on this cover/)).toBeNull();
  expect(send).not.toHaveBeenCalled();
});

it.each(['compact', 'full'] as const)('binds optional direction changes to the rendered %s work and waits for acknowledgement', mode => {
  const work = { ...base.work!, feedback: null };
  const feedback = (value: string) => document.querySelector<HTMLButtonElement>('[data-life-value="' + value + '"]')!;
  push({ work });
  render(<App chatSurfaceMode={mode} messages={[]} />);
  click('toggle');
  click('feedback_options');
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(feedback('encourage'));
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r1' }),
    { op: 'feedback', work_key: 'a', value: 'encourage' });
  expect(feedback('encourage')).toHaveAttribute('aria-pressed', 'false');
  expect(feedback('redirect')).toBeDisabled();
  push({ revision: 'r2', op: 'feedback', result: 'ok', work: { ...work, feedback: 'encourage' } });
  expect(feedback('encourage')).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(feedback('redirect'));
  push({ revision: 'r3', op: 'feedback', result: 'ok', work: { ...work, feedback: 'redirect' } });
  expect(feedback('redirect')).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(feedback('clear'));
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r3' }),
    { op: 'feedback', work_key: 'a', value: 'clear' });
  push({ revision: 'r4', op: 'feedback', result: 'ok', work });
  expect(feedback('clear')).toBeNull();
  expect(feedback('redirect')).toHaveAttribute('aria-pressed', 'false');
  fireEvent.click(feedback('encourage'));
  push({ revision: 'r5', op: 'feedback', result: 'stale', work: { ...work, key: 'b' } });
  expect(screen.getByText(/The work changed/)).toBeVisible();
  expect(button('feedback_options')).toHaveAttribute('aria-expanded', 'false');
  expect(ops()).toEqual(['feedback', 'feedback', 'feedback', 'feedback']);
});

const newer = { key: 'arch-A', kind: 'cover', title: 'Moon', stage: 2, created: '2026-12-03',
  seconds: 905, position: 1, has_prev: false, has_next: true } as const;
const older = { ...newer, key: 'arch-B', seconds: 901, position: 2, has_prev: true, has_next: false };
const archived = { can_browse_archive: true, work: { ...base.work!, feedback: null } };
function archiveToken() {
  const action = send.mock.calls[send.mock.calls.length - 1][1];
  if (!('archive_request' in action)) throw new Error('Expected a correlated archive command');
  return action.archive_request;
}

it.each(['full', 'compact'] as const)('pages over read-only originals separately from the current %s work', mode => {
  push({});
  render(<App chatSurfaceMode={mode} messages={[]} />);
  click('toggle');
  expect(button('archive')).toBeNull();
  push(archived);
  expect(send).not.toHaveBeenCalled();
  click('archive');
  push({ ...archived, op: 'archive', archive_request: archiveToken(), archive: newer, result: 'ok' });
  expect(screen.getByText('Draft 1')).toBeVisible();
  expect(screen.getByText(/view-only/)).toBeVisible();
  expect(screen.getByText(/Started on 2026-12-03/)).toBeVisible();
  expect(screen.getByText(/00:15:05/)).toBeVisible();
  expect(button('feedback_options')).toBeNull();
  expect(button('choose_journal')).toBeNull();
  expect(button('show_work')).toBeNull();
  expect(button('archive_newer')).toBeDisabled();
  click('archive_older');
  expect(send).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({
    op: 'archive', direction: 'older', archive_key: newer.key,
  }));
  push({ ...archived, op: 'archive', archive_request: archiveToken(), archive: older, result: 'ok' });
  push(archived); // A regular snapshot can omit the page without changing the revision.
  expect(screen.getByText('Draft 2')).toBeVisible();
  expect(screen.getByText(/00:15:01/)).toBeVisible();
  expect(button('archive_older')).toBeDisabled();
  click('show_archive');
  expect(send).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({
    op: 'show_archive', archive_key: older.key,
  }));
  push({ ...archived, op: 'show_archive', archive_request: archiveToken(), result: 'ok', request_id: 'read-only' });
  click('toggle');
  expect(button('feedback_options')).toBeVisible();
  click('show_work');
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ work: archived.work }), { op: 'show_work' });
  expect(ops()).toEqual(['archive', 'archive', 'show_archive', 'show_work']);
});

it('drops an unfinished archive read when the chat folds without blocking the next request', () => {
  push(archived);
  const { rerender } = render(<App chatSurfaceMode="compact" messages={[]} />);
  click('toggle');
  click('archive');
  const first = archiveToken();
  rerender(<App chatSurfaceMode="minimized" messages={[]} />);
  push({ ...archived, op: 'archive', archive_request: first, archive: newer, result: 'ok' });
  rerender(<App chatSurfaceMode="full" messages={[]} />);
  click('toggle');
  expect(button('show_archive')).toBeNull();
  expect(button('archive')).toBeEnabled();
  click('archive');
  const second = archiveToken();
  expect(second).not.toBe(first);
  push({ ...archived, op: 'archive', archive_request: second, archive: older, result: 'ok' });
  expect(button('show_archive')).toBeEnabled();
});

it.each(['timeout', 'stale'])('drops an unusable archive cursor after a page turn (%s)', reason => {
  vi.useFakeTimers();
  try {
    push(archived);
    render(<LifeSurface messages={[]} />);
    click('toggle');
    click('archive');
    push({ ...archived, op: 'archive', archive_request: archiveToken(), archive: newer, result: 'ok' });
    click('archive_older');
    const pending = archiveToken();
    if (reason === 'timeout') act(() => vi.advanceTimersByTime(15_001));
    else push({ ...archived, op: 'archive', archive_request: pending, result: 'stale' });
    expect(button('show_archive')).toBeNull();
    expect(button('archive')).toBeEnabled();
    click('archive');
    const next = archiveToken();
    push({ ...archived, op: 'archive', archive_request: pending, archive: older, result: 'ok' });
    expect(button('show_archive')).toBeNull();
    push({ ...archived, op: 'archive', archive_request: next, archive: newer, result: 'ok' });
    expect(button('show_archive')).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});

it('ignores dismissed, superseded and stale archive responses without opening history', () => {
  const openHistory = vi.fn();
  push(archived);
  render(<LifeSurface messages={[]} openHistory={openHistory} />);
  click('toggle');
  click('archive');
  const first = archiveToken();
  click('close');
  click('toggle');
  click('archive');
  const second = archiveToken();
  expect(second).not.toBe(first);
  push({ ...archived, op: 'archive', archive_request: first, archive: newer, result: 'ok' });
  expect(button('show_archive')).toBeNull();
  push({ ...archived, op: 'archive', archive_request: second, archive: older, result: 'ok' });
  click('show_archive');
  const retired = archiveToken();
  click('archive_back');
  push({ ...archived, op: 'show_archive', archive_request: retired, result: 'ok', request_id: 'late' });
  expect(button('show_work')).toBeVisible();
  click('archive');
  push({ ...archived, op: 'archive', archive_request: archiveToken(), archive: newer, result: 'ok' });
  push({ ...archived, revision: 'r2' });
  expect(button('show_archive')).toBeNull();
  expect(openHistory).not.toHaveBeenCalled();
});

it('refreshes a promise when the shelf is opened the next day and keeps the named original separate from the active draft', () => {
  const appointment = { reserved_for: '2026-12-31', reserved_title: 'Moon', can_reserve: false };
  push(appointment);
  render(<LifeSurface messages={[]} />);
  click('toggle');
  expect(ops()).toEqual(['sync']);
  expect(button('cancel')).toBeDisabled();
  push({ ...appointment, revision: 'r2', op: 'sync', result: 'ok', choices: ['Moon', 'Sun'] });
  click('choose');
  expect(send).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'r2' }), { op: 'choose', choice: 0 });
  const named = { latest_alias: 'Moon', latest_title: 'Moon', work: { ...base.work!, key: 'b', title: 'Autumn' } };
  push({ ...named, op: 'choose', result: 'ok' });
  expect(screen.getByText('Autumn')).toBeVisible();
  expect(button('restore')).toHaveTextContent('Undo');
  expect(screen.queryByText(/Original title/)).toBeNull();
  click('show_named');
  expect(ops()).toEqual(['sync', 'choose', 'show_named']);
});

it.each(['compact', 'full'] as const)('separates live %s progress from advice based on the request', mode => {
  const plan: LifePlan = { next: 'cover_layout', naming_day: '2026-12-31', status: 'local',
    cover_needed_s: 61, journal_needed_s: 30 };
  const timing = /when you asked.*up to 120 seconds/i;
  push({ can_compare: true });
  render(<App chatSurfaceMode={mode} messages={[]} />);
  click('toggle');
  click('compare');
  push({ can_compare: true, plan, op: 'compare', result: 'ok' });
  expect(button('review')).toBeNull();
  expect(screen.getByText(/2 min to next stage/)).toBeVisible();
  expect(screen.queryByText(timing)).toBeNull();
  push({ can_compare: true, plan: { ...plan, status: 'available' } });
  expect(button('review')).toHaveTextContent('fees may apply');
  expect(screen.queryByText(timing)).toBeNull();
  click('review');
  expect(button('review')).toBeDisabled();
  push({ can_compare: true, plan: { ...plan, status: 'pending' }, op: 'review', result: 'ok' });
  expect(button('review')).toBeNull();
  expect(screen.queryByText(timing)).toBeNull();
  fireEvent.pointerDown(document.body);
  const ready: LifePlan = { ...plan, status: 'ready', advice: {
    judgment: 'Cover', suggestion: 'Keep title open', conditions: 'If time permits',
    tradeoff: 'Delay story', uncertainty: 'Availability', ask_user: 'Is that OK?',
  } };
  push({ can_compare: true, plan: ready });
  expect(button('toggle')).toHaveAttribute('aria-expanded', 'false');
  click('toggle');
  expect(screen.getByText('Keep title open')).toBeVisible();
  expect(screen.getByText(timing)).toBeVisible();
  push({ can_compare: true, plan: { ...ready, cover_needed_s: 59 } });
  expect(screen.getByText(/Playlist cover · 1 min to next stage/)).toBeVisible();
  expect(screen.getByText('Keep title open')).toBeVisible();
  expect(screen.getByText(timing)).toBeVisible();
  push({ can_compare: true, plan: { ...plan, next: 'name_together' } });
  expect(screen.queryByText('Keep title open')).toBeNull();
  expect(screen.queryByText(timing)).toBeNull();
  expect(ops()).toEqual(['compare', 'review']);
});

it('counts a visible quiet discovery, never a hidden/minimized one', () => {
  push({ discover: true, mode: 'leisure', working: false, work: { ...base.work!, stage: 4, complete: true } });
  const { container } = render(<LifeSurface messages={[]} />);
  const toggle = button('toggle');
  expect(toggle).toHaveTextContent('New work');
  container.classList.add('is-minimized');
  watched.get(toggle)!(true);
  container.classList.remove('is-minimized');
  watched.get(toggle)!(false);
  expect(send).not.toHaveBeenCalled();
  watched.get(toggle)!(true);
  expect(ops()).toEqual(['displayed']);
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
});

it.each(['compact', 'full'] as const)('acknowledges only the matching rendered %s original after image load', mode => {
  push({});
  const id = 'hobby:life:ab12';
  const work: ChatMessage = { id: 'plugin-blocks-' + id + '-1-1', role: 'system', author: 'N.E.K.O.', time: '',
    blocks: [{ type: 'image', alt: 'Original', url: 'data:image/svg+xml;base64,PHN2Zy8+' }] };
  const { rerender } = render(<App chatSurfaceMode={mode} messages={[]} />);
  click('toggle');
  click('show_work');
  push({ op: 'show_work', request_id: id, result: 'ok' });
  rerender(<App chatSurfaceMode={mode} messages={[{ ...work, id: 'other' }, work]} />);
  const [other, original] = screen.getAllByAltText('Original');
  expect(watched.has(other)).toBe(false);
  expect(watched.has(original)).toBe(true);
  watched.get(original)!(true);
  expect(ops()).toEqual(['show_work']);
  Object.defineProperties(original, { complete: { value: true }, naturalWidth: { value: 360 } });
  fireEvent.load(original);
  expect(send).toHaveBeenLastCalledWith(expect.anything(), { op: 'opened', request_id: id });
  expect(ops()).toEqual(['show_work', 'opened']);
});

it.each(['pending', 'ok', 'unavailable', 'send failure', 'timeout', 'revision', 'role', 'work'] as const)(
  'acknowledges only a still-current original during a reservation refresh (%s)', result => {
    vi.useFakeTimers();
    try {
      const appointment = { reserved_for: '2027-01-02', reserved_title: 'Moon' };
      const id = 'hobby:life:refresh';
      const cover: ChatMessage = { id: 'plugin-blocks-' + id + '-1-1', role: 'system', author: 'N.E.K.O.', time: '',
        blocks: [{ type: 'image', alt: 'Loading cover', url: 'data:image/svg+xml;base64,PHN2Zy8+' }] };
      push({});
      const { rerender } = render(<App chatSurfaceMode="full" messages={[]} />);
      click('toggle');
      click('show_work');
      push({ ...appointment, op: 'show_work', result: 'ok', request_id: id });
      rerender(<App chatSurfaceMode="full" messages={[cover]} />);
      const image = screen.getByAltText('Loading cover');
      const observe = watched.get(image)!;
      observe(true);
      if (result === 'send failure') send.mockReturnValueOnce(false);
      click('toggle');
      expect(ops()).toEqual(['show_work', 'sync']);
      if (result === 'timeout') act(() => { vi.advanceTimersByTime(15001); });
      if (result === 'revision') push({ ...appointment, revision: 'r2' });
      if (result === 'role') push({ ...appointment, lanlan_name: 'B' });
      if (result === 'work') push({ ...appointment, work: { ...base.work!, key: 'b' } });
      if (result === 'ok' || result === 'unavailable') push({ ...appointment, op: 'sync', result });
      Object.defineProperties(image, { complete: { value: true }, naturalWidth: { value: 300 } });
      fireEvent.load(image);
      observe(true);
      if (['revision', 'role', 'work'].includes(result)) {
        expect(ops()).toEqual(['show_work', 'sync']);
      } else {
        if (result === 'pending') push({ ...appointment, op: 'sync', result: 'ok' });
        expect(ops()).toEqual(['show_work', 'sync', 'opened']);
        expect(send).toHaveBeenLastCalledWith(expect.anything(), { op: 'opened', request_id: id });
        expect(watched.has(image)).toBe(false);
      }
    } finally {
      vi.useRealTimers();
    }
  },
);

it.each([
  ['show_book', 'unavailable'], ['show_book', 'ok'], ['archive', 'unavailable'], ['archive', 'ok'],
  ['archive', 'dismissed'],
  ['show_source', 'unavailable'], ['show_source', 'empty'], ['show_source', 'ok'],
  ['show_source', 'marker'],
] as const)('keeps a loading original only if %s does not replace it (%s)', (op, result) => {
  const shelf = { ...archived, can_read_memory: true, can_browse_album: result === 'marker' };
  push(shelf);
  const id = 'hobby:life:loading';
  const work: ChatMessage = { id: 'plugin-blocks-' + id + '-1-1', role: 'system', author: 'N.E.K.O.', time: '',
    blocks: [{ type: 'image', alt: 'Still loading', url: 'data:image/svg+xml;base64,PHN2Zy8+' }] };
  render(<App chatSurfaceMode="full" messages={[work]} />);
  click('toggle');
  click('show_work');
  push({ ...shelf, op: 'show_work', request_id: id, result: 'ok' });
  const image = screen.getByAltText('Still loading');
  const observe = watched.get(image)!;
  observe(true);
  click('toggle');
  if (op === 'show_source') {
    click(shelf.can_browse_album ? 'album' : 'afternoons');
    const memory_request = lastMemoryId();
    if (result === 'marker') deliver(memory_request, { kind: 'unavailable', key: 'missing', position: 2, total: 2 });
    else if (result !== 'unavailable') deliver(memory_request, result === 'empty' ? null : article);
    push({ ...shelf, op, result: result === 'unavailable' ? result : 'ok', memory_request });
    if (result === 'marker') expect(button('album_prev')).toBeEnabled();
  } else if (op === 'archive') {
    click(op);
    const archive_request = archiveToken();
    if (result === 'dismissed') click('close');
    push({ ...archived, op, result: result === 'dismissed' ? 'ok' : result, archive_request,
      archive: result === 'unavailable' ? undefined : newer });
    if (result === 'dismissed') expect(button('toggle')).toHaveAttribute('aria-expanded', 'false');
  } else {
    click(op);
    push({ ...archived, op, result, request_id: result === 'ok' ? 'hobby:life:book' : undefined });
  }
  Object.defineProperties(image, { complete: { value: true }, naturalWidth: { value: 300 } });
  fireEvent.load(image);
  observe(true);
  const replaced = result === 'ok' || result === 'dismissed';
  expect(ops()).toEqual(replaced ? ['show_work', op] : ['show_work', op, 'opened']);
  if (!replaced) expect(send).toHaveBeenLastCalledWith(expect.anything(), { op: 'opened', request_id: id });
});

it('waits for the matching cover to be visible after changing layouts', () => {
  push({});
  const id = 'hobby:life:switch';
  const work: ChatMessage = { id: 'plugin-blocks-' + id + '-1-1', role: 'system', author: 'N.E.K.O.', time: '',
    blocks: [{ type: 'image', alt: 'Switched', url: 'data:image/svg+xml;base64,PHN2Zy8+' }] };
  const { rerender } = render(<App chatSurfaceMode="compact" messages={[]} />);
  click('toggle');
  click('show_work');
  push({ op: 'show_work', request_id: id, result: 'ok' });
  rerender(<App chatSurfaceMode="compact" messages={[work]} />);
  const first = screen.getByAltText('Switched');
  const oldObserver = watched.get(first)!;
  oldObserver(true);
  rerender(<App chatSurfaceMode="minimized" messages={[work]} />);
  expect(watched.has(first)).toBe(false);
  rerender(<App chatSurfaceMode="full" messages={[work]} />);
  const original = screen.getByAltText('Switched');
  expect(watched.has(original)).toBe(true);
  Object.defineProperties(original, { complete: { value: true }, naturalWidth: { value: 300 } });
  fireEvent.load(original);
  oldObserver(true);
  expect(ops()).toEqual(['show_work']);
  watched.get(original)!(true);
  expect(send).toHaveBeenLastCalledWith(expect.anything(), { op: 'opened', request_id: id });
  expect(ops()).toEqual(['show_work', 'opened']);
  expect(watched.has(original)).toBe(false);
});

it.each(['collapse', 'preview'])('observes the replacement original after compact history %s without new messages', async reason => {
  push({});
  const id = 'hobby:life:reopen';
  const work: ChatMessage = { id: 'plugin-blocks-' + id + '-1-1', role: 'system', author: 'N.E.K.O.', time: '',
    blocks: [{ type: 'image', alt: 'Reopened', url: 'data:image/svg+xml;base64,PHN2Zy8+' }] };
  const toggleHistory = () => fireEvent.click(document.querySelector('.compact-history-visibility-handle')!);
  const load = (image: HTMLElement) => {
    Object.defineProperties(image, { complete: { value: true }, naturalWidth: { value: 360 } });
    fireEvent.load(image);
  };
  const key = 'neko.reactChatWindow.compactExportHistoryOpen';
  vi.useFakeTimers();
  try {
    window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, JSON.stringify(['screenshot', 'export']));
    render(<App chatSurfaceMode="compact" compactChatState="input" messages={[work]} />);
    click('toggle');
    click('show_work');
    push({ op: 'show_work', request_id: id, result: 'ok' });
    const first = screen.getByAltText('Reopened');
    const oldObserver = watched.get(first)!;
    oldObserver(true);
    if (reason === 'preview') {
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
      await act(async () => { await vi.advanceTimersByTimeAsync(400); });
      fireEvent.click(document.querySelector('.compact-input-tool-item-export')!);
      fireEvent.click(document.querySelector('.compact-export-history-export')!);
      expect(document.querySelector('.compact-export-preview-region')).toBeInTheDocument();
    } else {
      toggleHistory();
      // The retiring node is still connected during the closing animation.
      expect(first).toBeInTheDocument();
    }
    expect(watched.has(first)).toBe(false);
    load(first);
    oldObserver(true);
    expect(ops()).toEqual(['show_work']);
    await act(async () => { await vi.advanceTimersByTimeAsync(COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS + 1); });
    expect(first).not.toBeInTheDocument();
    if (reason === 'preview') fireEvent.click(document.querySelector('.compact-export-preview-back')!);
    else toggleHistory();
    const next = screen.getByAltText('Reopened');
    expect(next).not.toBe(first);
    oldObserver(true);
    expect(ops()).toEqual(['show_work']);
    const newObserver = watched.get(next)!;
    newObserver(true);
    load(next);
    newObserver(true);
    expect(ops()).toEqual(['show_work', 'opened']);
    expect(send).toHaveBeenLastCalledWith(expect.anything(), { op: 'opened', request_id: id });
    expect(watched.has(first)).toBe(false);
    expect(watched.has(next)).toBe(false);
  } finally {
    vi.useRealTimers();
    window.localStorage.removeItem(key);
    window.localStorage.removeItem(COMPACT_TOOLBAR_STORAGE_KEY);
  }
});
