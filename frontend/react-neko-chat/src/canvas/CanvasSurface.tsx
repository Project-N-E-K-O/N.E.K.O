import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { ReactFlow, type Node, type NodeProps, type NodeChange } from '@xyflow/react';
import { i18n } from '../i18n';
import { MATERIAL_HEADER_HEIGHT, type CanvasFileFailure, type CanvasHostState, type CanvasImportResult } from './contracts';
import { MaterialContent, contentTraits, canResizeContent, type MaterialContentData } from './material-content';
import { dispatchCanvasGesture, isReleasedMouseCapture } from './material-input';
import { WorkdeskClient } from './workdesk-client';
import './canvas.css';
import { canvasBounds, screenToCanvas } from './canvas-view';
const t = (key: string, fallback: string, vars?: Record<string, string>) => i18n('canvas.' + key, fallback, vars);
const openFailed = () => t('openFailed', 'The file could not be opened.');
function fileFailure(result: CanvasFileFailure) {
  if (result.error === 'workdesk_full') return t('workdeskFull', 'The canvas has reached its content limit.');
  const maxBytes = result.maxBytes;
  if (result.error === 'canvas_material_too_large' && typeof maxBytes === 'number' && Number.isFinite(maxBytes) && maxBytes > 0) {
    return t('fileTooLarge', 'File exceeds the {{limit}} MiB limit.', { limit: String(maxBytes / (1024 * 1024)) });
  }
  if (result.error === 'canvas_material_changed') return t('fileChanged', 'The file changed while being read. Try it again when it is no longer changing.');
  return openFailed();
}
function describeImport(result: CanvasImportResult): ReactNode {
  if (result?.status === 'success') return '';
  if (!result?.results?.length) return result ? fileFailure(result) : openFailed();
  const imported = result.results.filter(item => item.status === 'success').length;
  if (imported === result.results.length) return fileFailure(result);
  return <>
    <div>{t('importSummary', 'Imported {{imported}} of {{total}} files.', { imported: String(imported), total: String(result.results.length) })}</div>
    <ol>
      {result.results.map(item => <li key={item.index} value={item.index + 1}>
        <bdi>{item.name}</bdi>{': '}{item.status === 'success' ? t('importDone', 'Imported') : fileFailure(item)}
      </li>)}
    </ol>
    <div>{t('importRetryFailed', 'To retry, drop only the files that failed.')}</div>
  </>;
}


type MaterialData = MaterialContentData & { exportCopy(id: string): void; resize(id: string, edge: string, event: React.PointerEvent): void };
type MaterialNode = Node<MaterialData, 'material'>;
type ResizeState = { id: string; pointerId: number; target: Element; edge: string; clientX: number; clientY: number; x: number; y: number; width: number; height: number; proportional: boolean; zoom: number };
function MaterialCard({ data }: NodeProps<MaterialNode>) {
  const { material, active } = data, traits = contentTraits(data.material.kind);
  const seen = useRef(data.visible); if (data.visible) seen.current = true;
  return <section className={'nk-canvas-material is-' + material.kind} style={{ '--nk-canvas-header-height': MATERIAL_HEADER_HEIGHT + 'px' } as React.CSSProperties} data-material-id={material.id} aria-busy={data.client.activating(material.id)}
    data-neko-canvas-surface={active && !traits.regions ? '' : undefined}>
    <header className="nk-canvas-drag-handle nk-canvas-drag-target"
      data-neko-canvas-surface={active && traits.regions ? '' : undefined}>
      <span title={material.name}>{material.name}{material.dirty || data.client.pending(material.id) ? ' •' : ''}</span>
      <button type="button" className="nodrag" aria-label={t('export', 'Export copy…')} title={t('export', 'Export copy…')}
        onClick={() => data.exportCopy(material.id)}>{material.kind === 'image'
          ? <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 3v10m-4-4 4 4 4-4M4 14v3h12v-3" fill="none" stroke="currentColor" strokeWidth="1.6" /></svg>
          : t('export', 'Export copy…')}</button>
    </header>
    <div className="nk-canvas-content">{!traits.lazy || seen.current ? <MaterialContent data={data} /> : null}</div>
    {['n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw'].map(edge => <div key={edge}
      className={'nk-canvas-resize nk-canvas-resize-' + edge + ' nodrag'} data-neko-canvas-surface={active ? '' : undefined}
      onPointerDown={event => data.resize(material.id, edge, event)} />)}
  </section>;
}
const nodeTypes = { material: MaterialCard };

// Keep the phase-one entry out of the production surface, including its drop target.
export default function CanvasSurface({ state, onReady, showAdd = false }: { state: CanvasHostState; onReady?: (error?: unknown) => void; showAdd?: boolean }) {
  const [message, setMessage] = useState<ReactNode>(''), [busy, setBusy] = useState(false), [dragOver, setDragOver] = useState(false);
  const [, redraw] = useState(0), alive = useRef(true), busyRef = useRef(false), resizeState = useRef<ResizeState | null>(null);
  const messageOwner = useRef<object>();
  const report = useCallback((value: ReactNode) => {
    const owner = {}; messageOwner.current = owner;
    if (alive.current) setMessage(value);
    return () => { if (alive.current && messageOwner.current === owner) setMessage(''); };
  }, []);
  const reportFailure = useCallback((error: unknown) => {
    const code = error instanceof Error ? error.message : '';
    if (code === 'draft_conflict') return report(t('draftConflict', 'Another view has taken over this material. Export a copy to keep your local unsaved draft; the other view will not be overwritten.'));
    if (code === 'workdesk_full') return report(t('draftNoSpace', 'The canvas is full. Export a copy to keep your changes.'));
    if (code === 'canvas_material_too_large') return report(t('draftTooLarge', 'This draft is too large to retain on the canvas. Export a copy to keep your changes.'));
    return report(t('retainFailed', 'Your draft could not be retained. Please retry.'));
  }, [report]);
  const [client] = useState(() => new WorkdeskClient(reportFailure));
  const view = client.state.view, zoom = view?.zoom || 1;
  const logicalBounds = canvasBounds(state.bounds, view);
  const origin = useRef(logicalBounds); origin.current = logicalBounds;
  useEffect(() => {
    alive.current = true; const unsubscribe = client.subscribe(() => { if (alive.current) redraw(value => value + 1); });
    void client.start();
    return () => { alive.current = false; unsubscribe(); client.stop(); };
  }, [client]);
  useEffect(() => { if (client.initialized) onReady?.(client.error); }, [client.initialized, client.error, onReady]);
  const updateResize = useCallback((event: PointerEvent) => {
    const start = resizeState.current; if (!start || event.pointerId !== start.pointerId) return;
    const dx = (event.clientX - start.clientX) / start.zoom, dy = (event.clientY - start.clientY) / start.zoom;
    let width: number, height: number;
    if (start.proportional) {
      const body = start.height - MATERIAL_HEADER_HEIGHT; if (body <= 0) return;
      const sx = (start.edge.includes('w') ? -dx : dx) / start.width, sy = (start.edge.includes('n') ? -dy : dy) / body;
      const both = /[ew]/.test(start.edge) && /[ns]/.test(start.edge);
      const scale = Math.max(1 / Math.max(start.width, body), 1 + (both ? (Math.abs(sx) >= Math.abs(sy) ? sx : sy) : /[ew]/.test(start.edge) ? sx : sy));
      width = start.width * scale; height = body * scale + MATERIAL_HEADER_HEIGHT;
    } else {
      width = Math.max(220, start.width + (start.edge.includes('w') ? -dx : start.edge.includes('e') ? dx : 0));
      height = Math.max(140, start.height + (start.edge.includes('n') ? -dy : start.edge.includes('s') ? dy : 0));
    }
    client.layout(start.id, { position: { x: start.x + (start.edge.includes('w') ? start.width - width : 0),
      y: start.y + (start.edge.includes('n') ? start.height - height : 0) }, width, height });
  }, [client]);
  const release = useCallback((event?: Event) => {
    if (event?.type === 'neko:canvas-input-cancelled' || (event?.type === 'blur' && !document.hasFocus())) client.cancelInput();
    const resize = resizeState.current;
    if (resize && event && 'pointerId' in event && (event as PointerEvent).pointerId !== resize.pointerId) return;
    if (resize && event?.type === 'pointerup') {
      if ((event as PointerEvent).button !== 0) return;
      updateResize(event as PointerEvent);
    } else if (resize && event?.type === 'lostpointercapture') {
      const pointer = event as PointerEvent;
      if (isReleasedMouseCapture(pointer, resize.target))
        updateResize(pointer);
    }
    resizeState.current = null;
    if (resize) redraw(value => value + 1);
    if (resize?.target.hasPointerCapture?.(resize.pointerId)) resize.target.releasePointerCapture(resize.pointerId);
    dispatchCanvasGesture(false);
    // The client reports failures once for each shared write.
    void client.flushAll().catch(() => {});
  }, [client, updateResize]);
  useEffect(() => {
    for (const event of ['pointerup', 'pointercancel', 'lostpointercapture', 'blur', 'neko:canvas-input-cancelled']) window.addEventListener(event, release);
    return () => { for (const event of ['pointerup', 'pointercancel', 'lostpointercapture', 'blur', 'neko:canvas-input-cancelled']) window.removeEventListener(event, release); };
  }, [release]);
  useEffect(() => { if (!state.active) { client.cancelInput(); release(); } }, [state.active, release, client]);
  useEffect(() => {
    const move = (event: PointerEvent) => {
      const start = resizeState.current;
      if (start && event.pointerId === start.pointerId && event.pointerType === 'mouse' && !(event.buttons & 1)) {
        updateResize(event); release();
      } else updateResize(event);
    };
    window.addEventListener('pointermove', move, true);
    return () => window.removeEventListener('pointermove', move, true);
  }, [updateResize, release]);
  const resize = useCallback((id: string, edge: string, event: React.PointerEvent) => {
    if (event.button !== 0) return; const material = client.material(id); if (!material) return;
    const current = { ...material, ...client.layouts.get(id) };
    if (!canResizeContent(material, current, event.currentTarget.closest('section'))) return;
    event.preventDefault(); event.stopPropagation(); release(); event.currentTarget.setPointerCapture?.(event.pointerId);
    resizeState.current = { id, edge, pointerId: event.pointerId, target: event.currentTarget, clientX: event.clientX, clientY: event.clientY,
      x: current.position.x, y: current.position.y, width: current.width, height: current.height, proportional: contentTraits(current.kind).proportional, zoom };
    dispatchCanvasGesture(true);
  }, [client, release, zoom]);
  const addPoint = () => screenToCanvas({ x: (state.bounds?.x || 0) + 80, y: (state.bounds?.y || 0) + 72 }, client.state.view);
  const open = useCallback(async () => {
    if (!window.nekoCanvasFiles || busyRef.current || !client.initialized || client.error) return;
    busyRef.current = true; setBusy(true); report('');
    try {
      const result = await window.nekoCanvasFiles.open({ point: addPoint() });
      if (result.status === 'cancelled') report(t('cancelled', 'Cancelled'));
      else if (result.status !== 'success') report(fileFailure(result));
    } catch { report(openFailed()); }
    finally { busyRef.current = false; if (alive.current) setBusy(false); }
  }, [client, report, state.bounds]);
  const exportCopy = useCallback(async (id: string) => {
    if (!window.nekoCanvasFiles || busyRef.current) return;
    busyRef.current = true; setBusy(true); report('');
    try {
      const material = client.material(id); if (!material) return;
      const content = contentTraits(material.kind).editable ? await client.exportCurrent(id)
        : { name: material.name, bytes: new Uint8Array(material.bytes), mime: material.mime };
      const result = await window.nekoCanvasFiles.exportCopy({ id, name: content.name, bytes: content.bytes, mime: content.mime });
      if (result.status === 'success') client.exportSaved(id);
      report(result.status === 'success' ? t('saved', 'Saved: {{name}}', { name: result.name })
        : result.status === 'cancelled' ? t('cancelled', 'Cancelled') : t('saveFailed', 'Saving failed. Your changes are retained.'));
    } catch { report(t('saveFailed', 'Saving failed. Your changes are retained.')); }
    finally { busyRef.current = false; if (alive.current) setBusy(false); }
  }, [client, report]);
  const onNodesChange = useCallback((changes: NodeChange<MaterialNode>[]) => {
    for (const change of changes) if (change.type === 'position' && change.position) client.layout(change.id,
      { position: { x: change.position.x + (origin.current?.x || 0), y: change.position.y + (origin.current?.y || 0) } }, change.dragging === false);
  }, [client]);
  const rendered: MaterialNode[] = client.state.materials.map(material => {
    const current = { ...material, ...client.layouts.get(material.id) }, bounds = logicalBounds;
    const visible = !!bounds && current.position.x < bounds.x + bounds.width && current.position.y < bounds.y + bounds.height
      && current.position.x + current.width > bounds.x && current.position.y + current.height > bounds.y;
    return { id: material.id, type: 'material', dragHandle: '.nk-canvas-drag-target',
      position: { x: current.position.x - (bounds?.x || 0), y: current.position.y - (bounds?.y || 0) },
      width: current.width, height: current.height,
      style: { width: current.width, height: current.height },
      data: { material, frame: { position: current.position, width: current.width, height: current.height },
        active: state.active, visible, bounds, client, exportCopy, open, report, resize,
        create: content => client.create(content, { x: current.position.x + 28, y: current.position.y + 28 })
          .catch(error => {
            if (error?.message !== 'workdesk_full') throw error;
            report(fileFailure({ status: 'failed', error: error.message }));
          }) } };
  });
  return <div className="nk-canvas-viewport" hidden={!state.active}>
    <ReactFlow<MaterialNode> nodes={rendered} edges={[]} nodeTypes={nodeTypes} onNodesChange={onNodesChange}
      onNodeDragStart={() => dispatchCanvasGesture(true)} onNodeDragStop={release}
      nodesConnectable={false} nodesFocusable={false} edgesFocusable={false} elementsSelectable={false}
      panOnDrag={false} panOnScroll={false} zoomOnScroll={false} zoomOnPinch={false} zoomOnDoubleClick={false}
      // Anchor dragging at press time, including when the first move already reaches the drop point.
      nodeDragThreshold={0} autoPanOnNodeDrag={false} deleteKeyCode={null} minZoom={zoom} maxZoom={zoom}
      viewport={{ x: 0, y: 0, zoom }} proOptions={{ hideAttribution: true }} />
    <div className={'nk-canvas-tools' + (dragOver ? ' is-drag-over' : '')} data-neko-canvas-surface={state.active && (showAdd || busy || message || client.error) ? '' : undefined}>
      {showAdd && <button type="button" className="nk-canvas-add" aria-label={t('add', 'Add material')} title={t('addHint', 'Add material or drop files here')}
        disabled={busy || !client.initialized || !!client.error} onClick={open}
        onDragOver={event => { if (event.dataTransfer.types.includes('Files')) { event.preventDefault(); event.dataTransfer.dropEffect = 'copy'; setDragOver(true); } }}
        onDragLeave={() => setDragOver(false)} onDrop={event => {
          event.preventDefault(); event.stopPropagation(); setDragOver(false);
          if (!event.dataTransfer.files.length || !window.nekoCanvasFiles?.importFiles || busyRef.current || !client.initialized || client.error) return;
          busyRef.current = true; setBusy(true); report('');
          void window.nekoCanvasFiles.importFiles(event.dataTransfer.files, { point: addPoint() })
            .then(result => { if (result?.status !== 'success') report(describeImport(result)); })
            .catch(() => report(openFailed()))
            .finally(() => { busyRef.current = false; if (alive.current) setBusy(false); });
        }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg></button>}
      <div role="status" aria-live="polite">{busy ? t('working', 'Working…') : message}</div>
      {!!client.error && <button type="button" onClick={() => { report(''); void client.start(); }}>{t('retry', 'Retry')}</button>}
    </div>
  </div>;
}
