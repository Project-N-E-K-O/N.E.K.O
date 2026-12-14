import { useEffect, useRef, useState } from 'react';
import { i18n } from '../i18n';
import { MATERIAL_HEADER_HEIGHT, type CanvasMaterial, type CanvasHostState, type CanvasContent } from './contracts';
import { loadCodeEditor, mountWord, type WordSession, type WordRegion, type WordViewState } from './content-adapters';
import { WorkdeskClient, type MaterialEditor } from './workdesk-client';
import { EditGate, dispatchCanvasGesture } from './material-input';

export type MaterialContentData = {
  material: CanvasMaterial; frame: Pick<CanvasMaterial, 'position' | 'width' | 'height'>;
  active: boolean; visible: boolean; bounds?: CanvasHostState['bounds']; client: WorkdeskClient;
  create(content: CanvasContent): Promise<unknown>; open(): void; report(message: string): () => void;
};
type MaterialData = MaterialContentData;
type CodeElement = HTMLElement & { value: string; readOnly: boolean; focusEditor?(): void; getSession?(): { state?: { doc?: string } }; setSession?(session: unknown): void };
const t = (key: string, fallback: string, vars?: Record<string, string>) => i18n('canvas.' + key, fallback, vars);
const currentText = (material: CanvasMaterial) => new TextDecoder('utf-8', { fatal: true }).decode(material.bytes);
function encodeText(value: string, material: CanvasMaterial) {
  const original = currentText(material), separator = original.includes('\r\n') ? '\r\n' : '\n';
  // The editor reads CRLF, LF and lone CR as line breaks. Unchanged text keeps its original bytes
  // so selection or scroll checkpoints cannot rewrite mixed or CR-only line endings.
  if (value.replace(/\r\n?/g, '\n') === original.replace(/\r\n?/g, '\n')) return new Uint8Array(material.bytes).slice();
  const encoded = new TextEncoder().encode(value.replace(/\r?\n/g, separator)), originalBytes = new Uint8Array(material.bytes);
  if (originalBytes[0] !== 0xef || originalBytes[1] !== 0xbb || originalBytes[2] !== 0xbf) return encoded;
  const bytes = new Uint8Array(encoded.length + 3); bytes.set([0xef, 0xbb, 0xbf]); bytes.set(encoded, 3); return bytes;
}

function TextContent({ data }: { data: MaterialData }) {
  const host = useRef<HTMLDivElement>(null), latest = useRef(data), binding = useRef<MaterialEditor | null>(null);
  const [failed, setFailed] = useState(false), [retry, setRetry] = useState(0);
  const code = useRef<CodeElement>();
  const inputFailure = useRef<() => void>();
  const clearFailure = useRef<() => void>();
  const applied = useRef(-1); latest.current = data;
  useEffect(() => {
    let disposed = false, element: CodeElement | undefined;
    setFailed(false);
    const { material, client } = latest.current;
    const edited = () => { if (client.owns(material.id)) client.changed(material.id); };
    const sessionChanged = () => { if (client.owns(material.id)) client.changed(material.id, false); };
    const loaded = loadCodeEditor().then(() => {
      if (disposed || !host.current) throw Error('editor-disposed');
      const textarea = document.createElement('textarea'); textarea.hidden = true;
      textarea.setAttribute('aria-label', material.name); textarea.value = currentText(latest.current.material);
      element = document.createElement('neko-inline-code') as CodeElement;
      element.readOnly = !latest.current.active || !client.owns(material.id); code.current = element;
      element.dataset.lang = material.name.split('.').pop() || ''; element.append(textarea);
      element.addEventListener('input', edited); element.addEventListener('sessionchange', sessionChanged); host.current.append(element);
    });
    let applying: Promise<void>;
    const apply: MaterialEditor['apply'] = material => applying = (async () => {
      await loaded; if (disposed || !element) return;
      // Same line-break rule as CodeMirror and encodeText(): CRLF, LF and lone CR.
      const value = currentText(material).replace(/\r\n?/g, '\n');
      const stored = material.editorState as { version?: number; state?: { doc?: string } } | undefined;
      const session = stored?.version === 1 && stored.state && (stored.state.doc === undefined || stored.state.doc === value)
        ? { ...stored, state: { ...stored.state, doc: value } } : { version: 1, state: { doc: value } };
      if (element.setSession) element.setSession(session); else element.querySelector('textarea')!.value = value;
      applied.current = material.contentRevision;
      setFailed(false); clearFailure.current?.(); clearFailure.current = undefined;
    })().catch(error => {
      if (!disposed) {
        setFailed(true);
        clearFailure.current = latest.current.report(t('editorFailed', 'The editor could not be opened. The original file is retained.'));
      }
      throw error;
    });
    void apply(latest.current.material).catch(() => {});
    const editor: MaterialEditor = { apply, available: () => applying.then(() => true, () => false), focus: async canFocus => {
      await loaded;
      if (disposed || !canFocus() || !element) return;
      // The claim was just granted; the read-only effect has not run yet and a read-only editor cannot take focus.
      element.readOnly = !latest.current.active || !client.owns(material.id);
      element.focusEditor?.();
    }, readingState: async () => {
      await loaded; if (!element || disposed) throw Error('editor-unavailable');
      // The desk already has the document for this revision.
      const session = element.getSession?.();
      if (session?.state) delete session.state.doc;
      return session;
    }, snapshot: async () => {
      await loaded; if (!element || disposed) throw Error('editor-unavailable');
      return { name: material.name, mime: 'text/plain;charset=utf-8', bytes: encodeText(element.value, latest.current.material), editorState: element.getSession?.() };
    } };
    binding.current = editor; client.register(material.id, editor);
    return () => {
      disposed = true; element?.removeEventListener('input', edited); element?.removeEventListener('sessionchange', sessionChanged);
      element?.remove(); code.current = undefined; client.register(material.id, null); binding.current = null;
    };
  }, [data.material.id, retry]);
  useEffect(() => { if (code.current) code.current.readOnly = !data.active || !data.client.owns(data.material.id); });
  useEffect(() => {
    if (applied.current === data.material.contentRevision || data.client.pending(data.material.id)) return;
    if (data.material.lastContentWriter === data.client.state.clientId && applied.current >= 0) { applied.current = data.material.contentRevision; return; }
    void binding.current?.apply(data.material).catch(() => {});
  }, [data.material.contentRevision, data.material.editorState, data.client.pending(data.material.id)]);
  return <><div ref={host} className="nk-canvas-text nodrag nowheel" />
    {failed && <button type="button" className="nk-canvas-editor-retry nodrag" data-neko-canvas-surface={data.active ? '' : undefined}
      onClick={() => setRetry(value => value + 1)}>{t('retry', 'Retry')}</button>}
    {!data.client.owns(data.material.id) && data.active && <EditGate data={data} failure={inputFailure} />}</>;
}

function wordViewportWidth(session: unknown, fallback: number): number {
  if (session !== undefined && (!session || typeof session !== 'object' || Array.isArray(session))) throw Error('Invalid document session');
  const width = (session as WordViewState | undefined)?.viewportWidth;
  if (width === undefined) return fallback;
  if (!Number.isFinite(width) || width <= 0) throw Error('Invalid document viewport');
  return width;
}
const wordReadingState = (session: unknown) => session && Object.keys(session).some(key => key !== 'viewportWidth') ? session as WordViewState : undefined;

type WordGeometry = { regions: WordRegion[]; documentRegion?: WordRegion; viewportWidth?: number; reportedWidth?: number; requestedWidth?: number };
function wordPresentation(geometry: WordGeometry, frame: MaterialData['frame']) {
  const bounds = geometry.documentRegion;
  // The editor viewport contains the complete paper column. Its own menus and
  // scroll geometry then share that same visible boundary, without outer gutters.
  const width = bounds ? Math.ceil(bounds.width) : geometry.viewportWidth || frame.width;
  const scale = frame.width / (bounds?.width || width), left = bounds ? -bounds.x * scale : 0;
  const height = (frame.height - MATERIAL_HEADER_HEIGHT) / scale;
  // Chromium may snap the iframe edges independently on fractional-DPI displays.
  // Accept a fractional difference only after requesting this exact width
  // and only when the reported viewport contains the entire paper column.
  const measured = geometry.reportedWidth;
  const snapped = bounds && measured !== undefined && geometry.requestedWidth === width
    && Math.abs(measured - width) <= 1 && bounds.x >= 0 && bounds.x + bounds.width <= measured;
  const fits = !!bounds && measured !== undefined && bounds.x >= 0 && bounds.x + bounds.width <= measured;
  const ready = !!bounds && (measured === undefined || (measured === width && fits) || snapped);
  let column: WordRegion | undefined;
  if (bounds) {
    const x = Math.max(0, bounds.x), y = Math.max(0, bounds.y), right = Math.min(snapped ? measured! : width, bounds.x + bounds.width);
    const bottom = Math.min(height, bounds.y + bounds.height);
    if (right > x && bottom > y) column = { x, y, width: right - x, height: bottom - y };
  }
  return { scale, left, width, height, ready, regions: bounds ? [...(column ? [column] : []), ...geometry.regions.slice(1)] : geometry.regions };
}
function WordContent({ data }: { data: MaterialData }) {
  const frame = useRef<HTMLIFrameElement>(null), latest = useRef(data), binding = useRef<MaterialEditor | null>(null);
  const [geometry, onGeometry] = useState<WordGeometry>({ regions: [] }), [failed, setFailed] = useState(false), [retry, setRetry] = useState(0);
  const applied = useRef(-1), sessionRef = useRef<WordSession | null>(null), readingZoom = useRef<number>();
  const loadedBytes = useRef<Uint8Array | null>(null), viewportWidth = useRef(data.frame.width), geometryRef = useRef(geometry);
  const clearFailure = useRef<() => void>();
  const inputFailure = useRef<() => void>();
  latest.current = data; geometryRef.current = geometry;
  useEffect(() => {
    let disposed = false, controller: AbortController | undefined, load: Promise<WordSession> | undefined, loadingRevision = -1, loadGeneration = 0;
    const { material, client } = latest.current;
    let openingState: unknown;
    const begin = (record: CanvasMaterial) => {
      if (load && loadingRevision === record.contentRevision) return load;
      let width: number;
      try { width = wordViewportWidth(record.editorState, record.width); }
      catch (error) { setFailed(true); return Promise.reject(error); }
      loadingRevision = record.contentRevision; openingState = record.editorState;
      const generation = ++loadGeneration;
      const current = () => !disposed && generation === loadGeneration;
      setFailed(false);
      controller?.abort(); sessionRef.current?.destroy(); sessionRef.current = null;
      viewportWidth.current = width; readingZoom.current = undefined;
      onGeometry({ regions: [], viewportWidth: viewportWidth.current });
      controller = new AbortController();
      load = mountWord(frame.current!, new Uint8Array(record.bytes), record.name, {
        onChange: () => {
          if (!current()) return;
          // Once loaded, the live document no longer matches the loaded bytes; an apply must reload rather than reuse it.
          if (sessionRef.current) { loadedBytes.current = null; loadingRevision = -1; }
          if (client.owns(material.id)) client.changed(material.id);
        },
        onSessionChange: session => {
          if (!current()) return;
          const previous = readingZoom.current; readingZoom.current = session.zoom;
          if (client.owns(material.id)) {
            if (previous && previous !== session.zoom) {
              const width = client.layouts.get(material.id)?.width ?? latest.current.frame.width;
              client.layout(material.id, { width: width * session.zoom / previous });
            }
            client.changed(material.id, false);
          }
        },
        onError: error => { if (current()) {
          if ((error as Error & { fatal?: boolean }).fatal) { load = undefined; loadingRevision = -1; applied.current = -1; setFailed(true); }
          clearFailure.current = latest.current.report(t('editorFailed', 'The editor could not be opened. The original file is retained.'));
        } },
        onSave: () => { if (latest.current.active) latest.current.report(t('saveUnavailable', 'Use Export copy to save the current content. Saving back or Save As is not available here yet.')); },
        onOpen: () => { if (latest.current.active) latest.current.open(); },
        onGesture: active => dispatchCanvasGesture(active && latest.current.active),
        onRegions: (regions, documentRegion, measuredWidth) => { if (current()) onGeometry({ regions, documentRegion, viewportWidth: viewportWidth.current, reportedWidth: measuredWidth ?? (frame.current?.clientWidth || undefined), requestedWidth: parseFloat(frame.current?.style.width || '') }); },
        onNew: content => {
          return latest.current.create(content);
        },
      }, controller.signal).then(async session => {
        if (!current()) { session.destroy(); throw new DOMException('Superseded', 'AbortError'); }
        sessionRef.current = session;
        const reading = wordReadingState(record.editorState);
        if (reading) await session.restoreSession(reading); else await session.fit('width');
        if (!current()) { session.destroy(); throw new DOMException('Superseded', 'AbortError'); }
        readingZoom.current = (await session.getSession()).zoom;
        loadedBytes.current = new Uint8Array(record.bytes).slice();
        clearFailure.current?.(); clearFailure.current = undefined;
        applied.current = record.contentRevision; return session;
      }).catch(error => {
        if (current()) {
          load = undefined; loadingRevision = -1; applied.current = -1; setFailed(true);
          sessionRef.current?.destroy(); sessionRef.current = null;
        }
        throw error;
      });
      void load.catch(() => {}); return load;
    };
    const editor: MaterialEditor = { available: async () => { try { return !!(await load); } catch { return false; } }, snapshot: async () => {
      const session = await load; if (!session || disposed) throw Error('editor-unavailable');
      const current = await session.checkpoint();
      return { name: material.name, mime: material.mime, bytes: current.bytes, editorState: { ...current.session, viewportWidth: viewportWidth.current } };
    }, readingState: async () => {
      const session = await load; if (!session || disposed) throw Error('editor-unavailable');
      return { ...await session.getSession(), viewportWidth: viewportWidth.current };
    }, focus: async canFocus => {
      const session = await load;
      if (!disposed && canFocus()) await session?.focus();
    }, apply: async record => {
      const width = wordViewportWidth(record.editorState, record.width);
      const bytes = new Uint8Array(record.bytes), previous = loadedBytes.current;
      const sameBytes = previous && previous.length === bytes.length && previous.every((value, index) => value === bytes[index]);
      if (!sameBytes || !sessionRef.current || !load) {
        // begin restores the opening revision. Only a newer reading state received
        // during that same load still needs applying after it resolves.
        const opening = begin(record);
        await opening;
        if (opening !== load) throw new DOMException('Superseded', 'AbortError');
        if (openingState === record.editorState || JSON.stringify(openingState) === JSON.stringify(record.editorState)) return;
      }
      const session = await load;
      if (width !== viewportWidth.current) { viewportWidth.current = width; onGeometry({ ...geometryRef.current, viewportWidth: width }); }
      const reading = wordReadingState(record.editorState);
      if (session && reading) await session.restoreSession(reading);
      if (session && session === sessionRef.current) {
        readingZoom.current = (await session.getSession()).zoom; loadedBytes.current = bytes.slice(); applied.current = record.contentRevision;
        clearFailure.current?.(); clearFailure.current = undefined;
      }
    } };
    binding.current = editor; client.register(material.id, editor);
    void begin(latest.current.material).catch(error => { if (!disposed && error?.name !== 'AbortError') clearFailure.current = latest.current.report(t('editorFailed', 'The editor could not be opened. The original file is retained.')); });
    return () => {
      disposed = true; controller?.abort(); sessionRef.current?.destroy(); sessionRef.current = null;
      client.register(material.id, null); binding.current = null; dispatchCanvasGesture(false);
    };
  }, [data.material.id, retry]);
  useEffect(() => {
    if (applied.current === data.material.contentRevision || data.client.pending(data.material.id)) return;
    if (data.material.lastContentWriter === data.client.state.clientId && applied.current >= 0) {
      applied.current = data.material.contentRevision; loadedBytes.current = new Uint8Array(data.material.bytes).slice(); return;
    }
    void binding.current?.apply(data.material).catch(error => { if (error?.name !== 'AbortError') clearFailure.current = data.report(t('editorFailed', 'The editor could not be opened. The original file is retained.')); });
  }, [data.material.contentRevision, data.material.editorState, data.client.pending(data.material.id)]);
  const presentation = wordPresentation(geometry, data.frame), scale = presentation.scale;
  const activating = data.client.activating(data.material.id);
  // An activation can replace the opaque editor. Keep its receiving surface
  // stable until the whole click sequence is acknowledged, including a second click.
  const receivingGeometry = useRef(geometry);
  if (!activating) receivingGeometry.current = geometry;
  const receiving = activating ? wordPresentation(receivingGeometry.current, data.frame) : presentation;
  const visible = data.active && !failed && presentation.ready ? presentation.regions : [];
  const gates = data.active && !failed && receiving.ready ? receiving.regions : [];
  const owned = data.client.owns(data.material.id) && !activating && !failed;
  // Losing the claim must also end keyboard editing in a frame that still has focus;
  // its later changes would no longer be retained.
  useEffect(() => { if (!owned && frame.current && document.activeElement === frame.current) frame.current.blur(); }, [owned]);
  const path = visible.map(rect => 'M' + rect.x + ' ' + rect.y + 'h' + rect.width + 'v' + rect.height + 'h' + -rect.width + 'Z').join(' ');
  return <>{failed && <button type="button" className="nk-canvas-editor-retry nodrag" data-neko-canvas-surface={data.active ? '' : undefined}
    onClick={() => {
      // Do not replace the only editor that may still hold an unacknowledged draft.
      void data.client.flush(data.material.id).then(() => setRetry(value => value + 1), () => {});
    }}>{t('retry', 'Retry')}</button>}
    {(owned ? visible : gates).map((rect, index) => owned
    ? <div key={index} aria-hidden="true" className="nk-canvas-word-region" data-neko-canvas-surface="" style={{ left: presentation.left + rect.x * scale, top: rect.y * scale, width: rect.width * scale, height: rect.height * scale }} />
    : <EditGate key={index} data={data} failure={inputFailure} surface focusable={index === 0} style={{ left: receiving.left + rect.x * receiving.scale, top: rect.y * receiving.scale, width: rect.width * receiving.scale, height: rect.height * receiving.scale }} />)}
    <iframe ref={frame} sandbox="allow-scripts" tabIndex={owned ? 0 : -1} title={data.material.name} className="nk-canvas-word nodrag nowheel"
      style={{ left: presentation.left, width: presentation.width, height: presentation.height, transform: `scale(${scale})`, transformOrigin: 'top left',
        clipPath: path ? 'path("' + path + '")' : 'inset(50%)', pointerEvents: owned ? 'auto' : 'none' }} /></>;
}

function ImageContent({ data }: { data: MaterialData }) {
  const { material } = data;
  const image = useRef<HTMLImageElement>(null);
  const [source, setSource] = useState<{ url: string; revision: number }>(), [decoded, setDecoded] = useState<string>();
  const [fitFailed, setFitFailed] = useState(false), [retry, setRetry] = useState(0);
  const clearFailure = useRef<() => void>();
  useEffect(() => {
    setDecoded(undefined); setFitFailed(false);
    const value = URL.createObjectURL(new Blob([material.bytes], { type: material.mime }));
    setSource({ url: value, revision: material.contentRevision });
    return () => URL.revokeObjectURL(value);
  }, [material.id, material.contentRevision]);
  // Movement does not start another fit: read the current presentation point
  // when decoding/showing or a native layout acknowledgement triggers a pass.
  useEffect(() => {
    const element = image.current;
    if (!source || source.revision !== material.contentRevision || decoded !== source.url || !element?.complete || !element.naturalWidth || !element.naturalHeight || !data.active || !data.visible) return;
    const current = data.frame, bounds = data.bounds, ratio = element.naturalHeight / element.naturalWidth;
    let width = current.width, height = width * ratio + MATERIAL_HEADER_HEIGHT;
    if (material.layoutRevision === 0) {
      const left = current.position.x - (bounds?.x || 0), top = current.position.y - (bounds?.y || 0);
      if (left < 0 || top < 0) return;
      const scale = Math.min(1, 680 / element.naturalWidth,
        Math.max(1, (bounds?.width || 800) - left - 24) / element.naturalWidth,
        Math.max(1, (bounds?.height || 600) - top - MATERIAL_HEADER_HEIGHT - 24) / element.naturalHeight);
      width = element.naturalWidth * scale; height = element.naturalHeight * scale + MATERIAL_HEADER_HEIGHT;
    }
    const succeeded = () => { setFitFailed(false); clearFailure.current?.(); clearFailure.current = undefined; };
    if (Math.abs(width - current.width) < .01 && Math.abs(height - current.height) < .01) { succeeded(); return; }
    let disposed = false;
    const failed = () => { if (!disposed) { setFitFailed(true); clearFailure.current = data.report(t('retainFailed', 'Your draft could not be retained. Please retry.')); } };
    void data.client.fitLayout(material.id, { width, height }, material.layoutRevision)
      .then(result => { if (!disposed) {
        if (result.status === 'success') succeeded();
        else if (result.error !== 'layout_conflict') failed();
      } }).catch(failed);
    return () => { disposed = true; };
  }, [source, decoded, retry, data.active, data.visible, material.id, material.contentRevision, material.layoutRevision,
    data.frame.width, data.frame.height, data.bounds?.x, data.bounds?.y, data.bounds?.width, data.bounds?.height]);
  return source ? <><img ref={image} src={source.url} data-decoded-revision={decoded === source.url ? source.revision : undefined}
    alt={material.name} draggable={false} className="nk-canvas-image nk-canvas-drag-target"
    onLoad={event => { if (event.currentTarget.complete && event.currentTarget.naturalWidth && event.currentTarget.naturalHeight
      && event.currentTarget.getAttribute('src') === source.url) setDecoded(source.url); }} />
    {fitFailed && <button type="button" className="nk-canvas-editor-retry nodrag" data-neko-canvas-surface={data.active ? '' : undefined}
      onClick={() => { setFitFailed(false); setRetry(value => value + 1); }}>{t('retry', 'Retry')}</button>}</> : null;
}


/** Supported content adapters share one outer frame; unknown files retain their bytes. */
const contentTypes = {
  text: { View: TextContent, editable: true, regions: false, lazy: false, proportional: false },
  word: { View: WordContent, editable: true, regions: true, lazy: true, proportional: false },
  image: { View: ImageContent, editable: false, regions: false, lazy: false, proportional: true },
  file: { View: undefined, editable: false, regions: false, lazy: false, proportional: false },
};
export function contentTraits(kind: CanvasMaterial['kind']) { return contentTypes[kind]; }
export function canResizeContent(material: CanvasMaterial, frame: MaterialContentData['frame'], container: Element | null) {
  if (!contentTraits(material.kind).proportional) return true;
  const image = container?.querySelector('img');
  return !!image?.complete && !!image.naturalWidth && !!image.naturalHeight
    && image.dataset.decodedRevision === String(material.contentRevision)
    && Math.abs(frame.height - MATERIAL_HEADER_HEIGHT - frame.width * image.naturalHeight / image.naturalWidth) < .01;
}
export function MaterialContent({ data }: { data: MaterialContentData }) {
  const Content = contentTraits(data.material.kind).View;
  return Content ? <Content data={data} /> : <p className="nk-canvas-unavailable nodrag">{t('noPreview', 'Preview unavailable. The original file can still be saved.')}</p>;
}
