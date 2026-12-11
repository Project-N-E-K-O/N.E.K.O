import { useEffect, useRef } from 'react';
import { i18n } from '../i18n';
import type { MaterialContentData } from './material-content';
import type { WorkdeskClient } from './workdesk-client';
const t = (key: string, fallback: string) => i18n('canvas.' + key, fallback);
export function replayMaterialGesture(client: WorkdeskClient, id: string, points: Array<{ x: number; y: number }>,
  modifiers: string[] = [], frame = false, clickCount = 1) {
  return client.activate(id, async (api, check) => {
    await new Promise<void>(resolve => requestAnimationFrame(() => resolve()));
    check();
    if (!api.replayGesture) throw Error('gesture-unavailable');
    const result = await api.replayGesture(id, { points, button: 'left', modifiers,
      ...(frame ? { frame: true } : {}), clickCount }) as { status?: string; error?: string };
    if (result?.status === 'failed') throw Error(result.error || 'gesture-failed');
  });
}
export function replayMaterialWheel(client: WorkdeskClient, id: string,
  wheel: { x: number; y: number; deltaX: number; deltaY: number; modifiers: string[]; frame?: boolean }) {
  return client.activate(id, async (api, check) => {
    await new Promise<void>(resolve => requestAnimationFrame(() => resolve()));
    check();
    if (!api.replayWheel) throw Error('gesture-unavailable');
    const result = await api.replayWheel(id, wheel) as { status?: string; error?: string };
    if (result?.status === 'failed') throw Error(result.error || 'gesture-failed');
  }, false);
}
export function isReleasedMouseCapture(event: Pick<PointerEvent, 'pointerType' | 'buttons' | 'target'>, target: Element) {
  return event.pointerType === 'mouse' && event.buttons === 0 && event.target === target && target.isConnected;
}
export function dispatchCanvasGesture(active: boolean): void {
  window.dispatchEvent(new CustomEvent('neko:canvas-gesture', { detail: { active } }));
}
function reportInputFailure(error: unknown, data: MaterialContentData) {
  if (error instanceof Error && error.message === 'input_cancelled') return;
  return data.report(error instanceof Error && error.message === 'draft_conflict'
    ? t('draftConflict', 'Another view has taken over this material. Export a copy to keep your local unsaved draft; the other view will not be overwritten.')
    : t('retainFailed', 'Your draft could not be retained. Please retry.'));
}
/** Finish the user's first gesture only after the previous view has retained its latest draft. */
/** `focusable` keeps one keyboard stop per material when several regions each render a gate. */
export function EditGate({ data, style, surface = false, focusable = true, failure }: { data: MaterialContentData; style?: React.CSSProperties; surface?: boolean;
  focusable?: boolean; failure: React.MutableRefObject<(() => void) | undefined> }) {
  const settle = (operation: Promise<void>) => {
    void operation.then(() => {
      failure.current?.(); failure.current = undefined;
    }, error => { const clear = reportInputFailure(error, data); if (clear) failure.current = clear; });
  };
  const held = useRef<{ pointerId: number; points: Array<{ x: number; y: number }>; modifiers: string[]; clickCount: number; target: Element } | null>(null);
  useEffect(() => {
    const cancel = () => {
      const gesture = held.current; held.current = null;
      if (gesture?.target.hasPointerCapture?.(gesture.pointerId)) gesture.target.releasePointerCapture(gesture.pointerId);
    };
    // Focusing an embedded editor blurs the parent Window without leaving the
    // document. Preserve a subsequent native press already held by this gate.
    const blur = () => { if (!document.hasFocus()) cancel(); };
    window.addEventListener('blur', blur);
    window.addEventListener('neko:canvas-input-cancelled', cancel);
    if (!data.active) cancel();
    return () => { window.removeEventListener('blur', blur); window.removeEventListener('neko:canvas-input-cancelled', cancel); cancel(); };
  }, [data.active]);
  const finish = (event: React.PointerEvent, cancelled = false) => {
    const gesture = held.current;
    if (!gesture || gesture.pointerId !== event.pointerId) return;
    held.current = null;
    if (event.currentTarget.hasPointerCapture?.(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    if (cancelled) return;
    gesture.points.push({ x: event.clientX, y: event.clientY });
    settle(replayMaterialGesture(data.client, data.material.id, gesture.points, gesture.modifiers, surface, gesture.clickCount));
  };
  return <div className="nk-canvas-edit-gate nodrag nowheel" style={style} data-neko-canvas-surface={surface ? '' : undefined}
    tabIndex={focusable ? 0 : -1} role="button" aria-label={data.material.name}
    onKeyDown={event => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      event.preventDefault(); event.stopPropagation();
      settle(data.client.activate(data.material.id, async () => {}));
    }}
    onPointerDown={event => {
      if (event.button !== 0) return;
      event.stopPropagation();
      const modifiers = [['shiftKey', 'shift'], ['ctrlKey', 'control'], ['altKey', 'alt'], ['metaKey', 'meta']]
        .filter(([key]) => event[key as 'shiftKey' | 'ctrlKey' | 'altKey' | 'metaKey']).map(([, name]) => name);
      held.current = { pointerId: event.pointerId, points: [{ x: event.clientX, y: event.clientY }], modifiers, clickCount: 1, target: event.currentTarget };
      event.currentTarget.setPointerCapture?.(event.pointerId);
    }} onMouseDown={event => {
      event.preventDefault(); event.stopPropagation();
      if (held.current) held.current.clickCount = Math.max(1, Math.min(3, event.detail || 1));
    }} onPointerMove={event => {
      const gesture = held.current;
      if (gesture?.pointerId === event.pointerId && gesture.points.length < 62) gesture.points.push({ x: event.clientX, y: event.clientY });
    }} onPointerUp={event => finish(event)} onPointerCancel={event => finish(event, true)} onLostPointerCapture={event => finish(event, !isReleasedMouseCapture(event, event.currentTarget))}
    onWheel={event => {
      event.preventDefault(); event.stopPropagation();
      const modifiers = [['shiftKey', 'shift'], ['ctrlKey', 'control'], ['altKey', 'alt'], ['metaKey', 'meta']]
        .filter(([key]) => event[key as 'shiftKey' | 'ctrlKey' | 'altKey' | 'metaKey']).map(([, name]) => name);
      settle(replayMaterialWheel(data.client, data.material.id, { x: event.clientX, y: event.clientY, deltaX: -event.deltaX, deltaY: -event.deltaY, modifiers, ...(surface ? { frame: true } : {}) }));
    }} />;
}
