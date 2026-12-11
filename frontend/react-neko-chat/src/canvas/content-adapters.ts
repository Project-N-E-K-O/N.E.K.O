import type { CanvasContent } from './contracts';
import { i18n } from '../i18n';

export interface WordSession {
  ready: Promise<unknown>;
  exportDocx(): Promise<Blob>;
  checkpoint(): Promise<WordCheckpoint>;
  getSession(): Promise<WordViewState>;
  restoreSession(session: WordViewState, options?: { focus?: boolean }): Promise<void>;
  focus(): Promise<void>;
  destroy(): void;
  fit(mode: string): Promise<unknown>;
}
export interface WordViewState {
  version: 1;
  zoom: number;
  page: number;
  scroll: { top: number; left: number };
  selection: { from: number; to: number } | null;
  undoTransfer: false;
  /** Logical editor viewport; material width alone determines its presentation scale. */
  viewportWidth?: number;
}
export interface WordCheckpoint { bytes: Uint8Array; session: WordViewState; revision: number }
export const WORD_REQUEST_TIMEOUT_MS = 15000;
export interface WordRegion { x: number; y: number; width: number; height: number }

const loading = new Map<string, Promise<void>>();
function asset(path: string): string {
  const version = (window as unknown as { __NEKO_REACT_CHAT_ASSET_VERSION__?: string }).__NEKO_REACT_CHAT_ASSET_VERSION__ || '1';
  return `/static/canvas/vendor/${path}?v=${encodeURIComponent(version)}`;
}

export function loadCodeEditor(): Promise<void> {
  if (customElements.get('neko-inline-code')) return Promise.resolve();
  const key = 'codemirror';
  if (!loading.has(key)) {
    const promise = new Promise<void>((resolve, reject) => {
      const script = document.createElement('script');
      script.src = asset('codemirror/codemirror.js');
      script.onload = () => customElements.get('neko-inline-code') ? resolve() : reject(new Error('Code editor unavailable'));
      script.onerror = () => { script.remove(); reject(new Error('Code editor could not be loaded')); };
      document.head.append(script);
    }).catch(error => { loading.delete(key); throw error; });
    loading.set(key, promise);
  }
  return loading.get(key)!;
}

// Runs only in the opaque-origin editor frame. It has no parent DOM or host
// APIs, and exposes only document operations rather than an arbitrary RPC.
const wordFrameBridge = String.raw`
(() => {
  let token = '', editor, disposed = false, sequence = 0, regionFrame = 0, resizeObserver, mutationObserver, viewport;
  let layoutEpoch = 0;
  let restoring = false, lastSession = '';
  const channel = 'neko-canvas-word';
  const emit = (event, extra = {}, transfer = []) => {
    if (!disposed && token) parent.postMessage({ channel, token, type: 'event', id: ++sequence, event, ...extra }, '*', transfer);
  };
  const reportRegions = () => {
    if (regionFrame) clearTimeout(regionFrame);
    regionFrame = 0;
    if (!editor || disposed) return;
    const extent = document.getElementById('word').getBoundingClientRect();
    const pages = editor.pages().map(page => page.getBoundingClientRect());
    const column = pages.length ? { x: Math.min(...pages.map(page => page.left)), y: Math.min(...pages.map(page => page.top)),
      right: Math.max(...pages.map(page => page.right)), bottom: Math.max(...pages.map(page => page.bottom)) } : null;
    const documentRegion = column && column.right > column.x && column.bottom > column.y
      ? { x: column.x, y: column.y, width: column.right - column.x, height: column.bottom - column.y } : null;
    const elements = [...editor.element.shadowRoot.querySelectorAll(
      '.dve-titlebar,.dve-ribbon,[data-quick-access-row],.dve-status,[popover]:popover-open,dialog[open],[role="dialog"],[role="menu"],[role="listbox"]')];
    const rects = [];
    if (documentRegion) {
      const x = Math.max(0, column.x), y = Math.max(0, column.y), right = Math.min(extent.width, column.right), bottom = Math.min(extent.height, column.bottom);
      if (right > x && bottom > y) rects.push({ x, y, width: right - x, height: bottom - y });
    }
    for (const element of elements) {
      if (typeof element.checkVisibility === 'function' && !element.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
      const style = getComputedStyle(element), rect = element.getBoundingClientRect();
      if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0 || rect.width <= 0 || rect.height <= 0) continue;
      const x = Math.max(0, rect.left), y = Math.max(0, rect.top);
      const right = Math.min(extent.width, rect.right), bottom = Math.min(extent.height, rect.bottom);
      if (right > x && bottom > y) rects.push({ x, y, width: right - x, height: bottom - y });
    }
    emit('regions', { rects, documentRegion, layoutEpoch, viewport: { width: extent.width, height: extent.height } });
    reportSession();
  };
  // A fully clipped frame can suspend rAF before its first hit regions exist.
  // Batch only in response to layout events; do not depend on frame visibility.
  const scheduleRegions = () => { if (!disposed && !regionFrame) regionFrame = setTimeout(reportRegions, 0); };
  const reportSession = () => {
    if (!editor || disposed || restoring) return;
    const session = editor.getSession(), signature = JSON.stringify(session);
    if (signature !== lastSession) { lastSession = signature; emit('session', { session }); }
  };
  const selectPrintParagraph = event => {
    if (event.detail !== 3 || event.button !== 0 || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey
      || !event.target.closest?.('.dve-print-text')) return;
    // The print renderer has already mapped the hit to a ProseMirror position.
    // A textblock spans all its printed lines and inline runs, even across pages.
    const view = editor.element.core?.view;
    const selection = view?.state.selection;
    if (!view?.hasFocus() || !selection?.empty || !selection.$head.parent.isTextblock) return;
    editor.element.focusText({ from: selection.$head.start(), to: selection.$head.end() });
    reportSession();
  };
  const onScroll = () => { scheduleRegions(); reportSession(); };
  const stopRegions = () => {
    if (regionFrame) clearTimeout(regionFrame);
    regionFrame = 0;
    resizeObserver?.disconnect(); mutationObserver?.disconnect();
    viewport?.removeEventListener('scroll', onScroll);
    document.removeEventListener('selectionchange', reportSession);
    document.removeEventListener('keyup', reportSession, true);
    document.removeEventListener('pointerup', reportSession, true);
    editor?.element.shadowRoot?.removeEventListener('click', selectPrintParagraph);
    editor?.element.shadowRoot?.removeEventListener('toggle', scheduleRegions, true);
    window.removeEventListener('resize', scheduleRegions);
  };
  const fit = async () => {
    if (!editor || disposed) return;
    const viewport = editor.viewport(), page = editor.pages()[0];
    if (!viewport?.clientWidth || !page) return;
    const width = page.getBoundingClientRect().width;
    // The editor's status API rounds zoom to a whole percent. Round down here
    // so its own rounding cannot put the right paper edge outside the frame.
    const zoom = width ? Math.floor(editor.getZoom() * viewport.clientWidth / width * 100) / 100 : 0;
    if (zoom > 0) await editor.setZoom(zoom);
    await editor.element.updateComplete;
    reportRegions();
  };
  window.addEventListener('message', async event => {
    const message = event.data;
    if (event.source !== parent || !message || message.channel !== channel || !Number.isSafeInteger(message.id)) return;
    if (!token && message.command === 'init' && typeof message.token === 'string') token = message.token;
    if (!token || token !== message.token || disposed) return;
    if (message.command === 'measure') {
      layoutEpoch = message.layoutEpoch;
      scheduleRegions();
      return;
    }
    const reply = (data, error, transfer = []) => parent.postMessage({ channel, token, type: 'result', id: message.id, data, error }, '*', transfer);
    try {
      if (message.command === 'init') {
        if (editor || !window.WordEditorKit) throw new Error('Word editor unavailable');
        editor = window.WordEditorKit.mount(document.getElementById('word'), {
          bytes: new Uint8Array(message.bytes), title: message.name, locale: message.locale, newDocumentName: message.newDocumentName,
          onChange: () => { emit('change'); scheduleRegions(); }, onError: () => emit('error'),
          onSave: () => emit('save', { command: 'save' }), onSaveAs: () => emit('save', { command: 'saveAs' }), onOpen: () => emit('open'),
          onNew: async file => { const bytes = await file.arrayBuffer(); emit('new', { bytes, name: file.name }, [bytes]); }
        });
        await editor.ready;
        if (disposed) return;
        const style = document.createElement('style');
        style.textContent = '.dve-canvas{padding:0!important;background:var(--canvas)!important}.dve-print-page,.dve-paper{box-shadow:none!important}'
          + '.dve-print-pages{gap:0!important}.dve-print-page+.dve-print-page{box-shadow:inset 0 1px var(--line)!important}';
        editor.element.shadowRoot?.append(style);
        viewport = editor.viewport();
        viewport?.addEventListener('scroll', onScroll, { passive: true });
        document.addEventListener('selectionchange', reportSession);
        document.addEventListener('keyup', reportSession, true);
        document.addEventListener('pointerup', reportSession, true);
        editor.element.shadowRoot?.addEventListener('click', selectPrintParagraph);
        editor.element.shadowRoot?.addEventListener('toggle', scheduleRegions, true);
        window.addEventListener('resize', scheduleRegions);
        resizeObserver = new ResizeObserver(scheduleRegions);
        if (viewport) resizeObserver.observe(viewport);
        mutationObserver = new MutationObserver(scheduleRegions);
        mutationObserver.observe(editor.element.shadowRoot, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
        await fit();
        lastSession = JSON.stringify(editor.getSession());
        reply(null);
      } else if (message.command === 'checkpoint') {
        if (!editor) throw new Error('Word editor unavailable');
        const blob = await editor.exportDocx(), output = await blob.arrayBuffer();
        reply({ bytes: output, session: editor.getSession() }, undefined, [output]);
      } else if (message.command === 'getSession') {
        if (!editor) throw new Error('Word editor unavailable');
        reply(editor.getSession());
      } else if (message.command === 'restoreSession') {
        if (!editor) throw new Error('Word editor unavailable');
        restoring = true;
        try { await editor.restoreSession(message.session, { focus: message.focus === true });
          lastSession = JSON.stringify(editor.getSession()); reportRegions(); reply(null);
        } finally { restoring = false; }
      } else if (message.command === 'focus') {
        if (!editor) throw new Error('Word editor unavailable');
        editor.focus(); reply(null);
      } else if (message.command === 'fit') { await fit(); reply(null); }
      else if (message.command === 'destroy') { stopRegions(); editor?.destroy(); reply(null); disposed = true; }
      else throw new Error('Unsupported document operation');
    } catch (_) { reply(undefined, 'Document operation failed'); }
  });
  document.addEventListener('pointerdown', () => emit('gesture', { active: true }), true);
  for (const event of ['pointerup', 'pointercancel', 'lostpointercapture']) document.addEventListener(event, () => emit('gesture', { active: false }), true);
  window.addEventListener('blur', () => emit('gesture', { active: false }));
})();`;

function wordViewState(value: unknown): WordViewState {
  const state = value as WordViewState;
  if (!state || state.version !== 1 || !Number.isFinite(state.zoom) || state.zoom <= 0
    || (state.viewportWidth !== undefined && (!Number.isFinite(state.viewportWidth) || state.viewportWidth <= 0))
    || !Number.isSafeInteger(state.page) || state.page < 1 || !state.scroll
    || !Number.isFinite(state.scroll.top) || !Number.isFinite(state.scroll.left)
    || state.undoTransfer !== false || (state.selection !== null && (!state.selection
      || !Number.isFinite(state.selection.from) || !Number.isFinite(state.selection.to))))
    throw new Error('Invalid document session');
  return state;
}

export async function mountWord(frame: HTMLIFrameElement, bytes: Uint8Array, name: string,
  callbacks: { onChange(): void; onError(error: Error): void; onSave(command: 'save' | 'saveAs'): void; onOpen(): void;
    onGesture(active: boolean): void; onRegions(regions: WordRegion[], documentRegion?: WordRegion, measuredWidth?: number): void;
    onCheckpoint?(checkpoint: WordCheckpoint): void | Promise<void>;
    onSessionChange?(session: WordViewState): void;
    onNew?(content: CanvasContent): void | Promise<unknown> },
  signal: AbortSignal, options: { timeoutMs?: number } = {},
): Promise<WordSession> {
  const timeoutMs = options.timeoutMs ?? WORD_REQUEST_TIMEOUT_MS;
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) throw new Error('Invalid document deadline');
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
  const fetchController = new AbortController();
  let fetchTimer: ReturnType<typeof setTimeout> | undefined;
  const vendor = await Promise.race([
    (async () => {
      const response = await fetch(asset('ooxml-word/editor.js'), { signal: AbortSignal.any([signal, fetchController.signal]) });
      if (!response.ok) throw new Error('Word editor could not be loaded');
      return response.text();
    })(),
    new Promise<never>((_, reject) => { fetchTimer = setTimeout(() => {
      reject(new Error('Document asset timed out')); fetchController.abort();
    }, timeoutMs); }),
  ]).finally(() => clearTimeout(fetchTimer));
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
  frame.setAttribute('sandbox', 'allow-scripts');
  const channel = 'neko-canvas-word';
  const token = Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('');
  const pending = new Map<number, { resolve(value: unknown): void; reject(error: Error): void; timer: ReturnType<typeof setTimeout> }>();
  let sequence = 0, lastEvent = 0, disposed = false, initialized = false, revision = 0;
  let latest: WordCheckpoint | undefined, draining: Promise<WordCheckpoint> | null = null;
  let cancelLoad: ((error: Error) => void) | undefined;
  let layoutEpoch = 0, requestedSize = '';
  const size = () => frame.style.width + '/' + frame.style.height;
  const layoutObserver = new MutationObserver(() => {
    if (requestedSize === size()) return;
    requestedSize = size();
    frame.contentWindow?.postMessage({ channel, token, command: 'measure', id: ++sequence, layoutEpoch: ++layoutEpoch }, '*');
  });
  const navigation = () => fail(new Error('Word editor navigated'));
  const frameError = () => fail(new Error('Word editor frame failed'));
  const navigationObserver = new MutationObserver(() => navigation());
  function fail(error: Error) {
    if (disposed) return;
    try { frame.contentWindow?.postMessage({ channel, token, command: 'destroy', id: ++sequence }, '*'); } catch (_) {}
    finish(error); callbacks.onError(Object.assign(error, { fatal: true }));
  }
  function receive(event: MessageEvent) {
    const message = event.data;
    if (disposed || event.source !== frame.contentWindow || event.origin !== 'null' || !message
      || message.channel !== channel || message.token !== token || !Number.isSafeInteger(message.id)) return;
    if (message.type === 'result') {
      const request = pending.get(message.id);
      if (!request) return;
      pending.delete(message.id); clearTimeout(request.timer);
      if (message.error) request.reject(new Error('Document operation failed'));
      else request.resolve(message.data);
    } else if (message.type === 'event' && message.id > lastEvent) {
      lastEvent = message.id;
      if (message.event === 'change') {
        revision += 1; callbacks.onChange();
        if (initialized && callbacks.onCheckpoint && !draining) void checkpoint().catch(error => { if (!disposed) callbacks.onError(error); });
      } else if (message.event === 'session') {
        try { callbacks.onSessionChange?.(wordViewState(message.session)); } catch (_) { /* Invalid state is ignored. */ }
      }
      else if (message.event === 'gesture' && typeof message.active === 'boolean') callbacks.onGesture(message.active);
      else if (message.event === 'save' && ['save', 'saveAs'].includes(message.command)) callbacks.onSave(message.command);
      else if (message.event === 'open') callbacks.onOpen();
      else if (message.event === 'new') {
        if (!(message.bytes instanceof ArrayBuffer) || !message.bytes.byteLength || typeof message.name !== 'string' || !message.name.trim()) return;
        if (!callbacks.onNew) { callbacks.onError(new Error('Creating a document is unavailable')); return; }
        try {
          void Promise.resolve(callbacks.onNew({ bytes: new Uint8Array(message.bytes).slice(), name: message.name,
            mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' })).catch(callbacks.onError);
        } catch (error) { callbacks.onError(error instanceof Error ? error : new Error('Creating a document failed')); }
      }
      else if (message.event === 'error') {
        const error = new Error('Document operation failed');
        for (const waiting of pending.values()) { clearTimeout(waiting.timer); waiting.reject(error); }
        pending.clear(); callbacks.onGesture(false); callbacks.onError(error);
      }
      else if (message.event === 'regions' && Array.isArray(message.rects)) {
        if (message.layoutEpoch !== layoutEpoch || requestedSize !== size()) return;
        const viewport = message.viewport;
        const width = frame.clientWidth, height = frame.clientHeight;
        if (!viewport || !Number.isFinite(viewport.width) || !Number.isFinite(viewport.height)
          || viewport.width <= 0 || viewport.height <= 0 || Math.abs(viewport.width - width) > 1 || Math.abs(viewport.height - height) > 1) return;
        const clip = (rect: WordRegion | undefined): WordRegion | undefined => {
          if (!rect || ![rect.x, rect.y, rect.width, rect.height].every(value => typeof value === 'number' && Number.isFinite(value))
            || rect.width <= 0 || rect.height <= 0) return;
          const x = Math.max(0, rect.x), y = Math.max(0, rect.y);
          const right = Math.min(viewport.width, rect.x + rect.width), bottom = Math.min(viewport.height, rect.y + rect.height);
          if (right > x && bottom > y) return { x, y, width: right - x, height: bottom - y };
        };
        const regions = message.rects.slice(0, 128).map(clip).filter((rect: WordRegion | undefined): rect is WordRegion => !!rect);
        const column = clip(message.documentRegion);
        const first = regions[0], documentRegion = column && first && first.x === column.x && first.y === column.y
          && first.width === column.width && first.height === column.height ? message.documentRegion as WordRegion : undefined;
        if (documentRegion) callbacks.onRegions(regions, documentRegion, viewport.width); else callbacks.onRegions(regions);
      }
    }
  }
  const request = (command: string, extra: Record<string, unknown> = {}, transfer: Transferable[] = [], remainingMs = timeoutMs) => new Promise<unknown>((resolve, reject) => {
    if (disposed || !frame.contentWindow) { reject(new Error('Word editor unavailable')); return; }
    const id = ++sequence;
    const timer = setTimeout(() => { pending.delete(id); reject(new Error('Document operation timed out')); }, remainingMs);
    pending.set(id, { resolve, reject, timer });
    try { frame.contentWindow.postMessage({ channel, token, command, id, ...extra }, '*', transfer); }
    catch (error) { clearTimeout(timer); pending.delete(id); reject(error); }
  });
  async function checkpoint(): Promise<WordCheckpoint> {
    if (disposed) throw new Error('Word editor unavailable');
    const since = revision;
    if (!draining) {
      const deadline = Date.now() + timeoutMs;
      let timer: ReturnType<typeof setTimeout>;
      // A complete export overtaken by later input. The deadline bounds stalled
      // requests, not continuous typing: when it expires with such an export in
      // hand, that export is returned and the newer input is retained by the next checkpoint.
      let overtaken: WordCheckpoint | undefined;
      const fallback = () => overtaken && { ...overtaken, bytes: overtaken.bytes.slice() };
      const remaining = () => {
        const ms = deadline - Date.now();
        if (ms <= 0) throw new Error('Document operation timed out');
        return ms;
      };
      const drain = (async () => {
        for (;;) {
          remaining();
          const current = revision;
          if (latest && latest.revision === current) {
            const session = wordViewState(await request('getSession', {}, [], remaining()));
            if (revision !== current) { overtaken = latest; continue; }
            return { ...latest, bytes: latest.bytes.slice(), session };
          }
          const value = await request('checkpoint', {}, [], remaining()) as { bytes?: unknown; session?: unknown };
          if (!(value?.bytes instanceof ArrayBuffer)) throw new Error('Invalid document output');
          const session = wordViewState(value.session);
          if (revision !== current) {
            overtaken = { bytes: new Uint8Array(value.bytes).slice(), session, revision: current };
            continue;
          }
          const candidate = { bytes: new Uint8Array(value.bytes).slice(), session, revision: current };
          await callbacks.onCheckpoint?.({ ...candidate, bytes: candidate.bytes.slice() });
          latest = candidate;
          if (revision === current) return { ...latest, bytes: latest.bytes.slice() };
          overtaken = latest;
        }
      })();
      const timeout = () => new Error('Document operation timed out');
      draining = Promise.race([
        drain.catch(error => {
          const result = error instanceof Error && error.message === timeout().message ? fallback() : undefined;
          if (result) return result; throw error;
        }),
        new Promise<WordCheckpoint>((resolve, reject) => {
          timer = setTimeout(() => { const result = fallback(); if (result) resolve(result); else reject(timeout()); }, timeoutMs);
        }),
      ]).finally(() => { clearTimeout(timer); draining = null; });
    }
    const result = await draining;
    // Joining an older drain may settle on an export that predates this caller's input.
    return result.revision >= since ? result : checkpoint();
  }
  function finish(error: Error) {
    if (disposed) return;
    disposed = true;
    cancelLoad?.(error);
    window.removeEventListener('message', receive);
    frame.removeEventListener('load', navigation);
    frame.removeEventListener('error', frameError);
    navigationObserver.disconnect();
    layoutObserver.disconnect();
    signal.removeEventListener('abort', destroy);
    for (const waiting of pending.values()) { clearTimeout(waiting.timer); waiting.reject(error); }
    pending.clear();
    callbacks.onGesture(false);
    callbacks.onRegions([]);
  }
  function destroy() {
    if (disposed) return;
    try { frame.contentWindow?.postMessage({ channel, token, command: 'destroy', id: ++sequence }, '*'); } catch (_) {}
    finish(new DOMException('Aborted', 'AbortError'));
  }
  window.addEventListener('message', receive);
  signal.addEventListener('abort', destroy, { once: true });
  frame.addEventListener('error', frameError);
  try {
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => { cleanup(); reject(new Error('Word editor frame timed out')); }, timeoutMs);
      const loaded = () => { cleanup(); resolve(); };
      const cleanup = () => { clearTimeout(timer); frame.removeEventListener('load', loaded); cancelLoad = undefined; };
      cancelLoad = error => { cleanup(); reject(error); };
      frame.addEventListener('load', loaded, { once: true });
      const escape = (script: string) => script.replace(/<\/script/gi, '<\\/script');
      frame.srcdoc = `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'wasm-unsafe-eval' blob:; style-src 'unsafe-inline'; font-src data: blob:; img-src data: blob:; connect-src data: blob:; worker-src blob:; base-uri 'none'; form-action 'none'"><style>html,body,#word{margin:0;width:100%;height:100%;overflow:hidden;background:transparent}</style></head><body><div id="word"></div><script>${escape(vendor)}\n<\/script><script>${escape(wordFrameBridge)}<\/script></body></html>`;
    });
    frame.addEventListener('load', navigation);
    navigationObserver.observe(frame, { attributes: true, attributeFilter: ['src', 'srcdoc'] });
    const copy = bytes.slice().buffer;
    requestedSize = size();
    layoutObserver.observe(frame, { attributes: true, attributeFilter: ['style'] });
    const ready = request('init', { layoutEpoch, bytes: copy, name, locale: document.documentElement.lang || 'en',
      newDocumentName: i18n('canvas.newDocumentName', 'Document.docx') }, [copy]);
    await ready;
    initialized = true;
    if (revision && callbacks.onCheckpoint) void checkpoint().catch(error => { if (!disposed) callbacks.onError(error); });
    return { ready, destroy, fit: () => request('fit'), checkpoint,
      focus: async () => { await request('focus'); },
      getSession: async () => wordViewState(await request('getSession')),
      restoreSession: async (session, settings = {}) => { await request('restoreSession', { session: wordViewState(session), focus: settings.focus === true }); },
      exportDocx: async () => {
        const result = await checkpoint();
        return new Blob([result.bytes.slice().buffer], { type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' });
      } };
  } catch (error) { destroy(); throw error; }
}
