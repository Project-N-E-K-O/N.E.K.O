import type { CanvasContent, CanvasDesk, CanvasDeskState, CanvasMaterial } from './contracts';

export interface MaterialEditor {
  snapshot(): Promise<CanvasContent & { editorState?: unknown }>;
  apply(material: CanvasMaterial): Promise<void>;
  focus?(canFocus: () => boolean): Promise<void>;
  available?(): Promise<boolean>;
  readingState?(): Promise<unknown>;
}
type Writer = { claimId?: string; ready?: boolean; revision: number; changed: number; committed: number;
  /** The `changed` count of the latest text edit; anything newer is reading state only. */
  edit: number; edited: boolean; clearFailure?: () => void; /** `changed` covered by a rescue copy awaiting its save result. */ exported?: number; running?: Promise<void>; claiming?: Promise<CanvasMaterial>; timer?: ReturnType<typeof setTimeout> };
/** Longest an activation waits for editor focus before replaying input. */
const FOCUS_WAIT_MS = 1000;
type Layout = { position?: { x: number; y: number }; width?: number; height?: number };

/** A view's pending operations, never a second material store. Durable state belongs to the native desk. */
export class WorkdeskClient {
  state: CanvasDeskState = { revision: -1, materials: [] };
  readonly editors = new Map<string, MaterialEditor>();
  readonly layouts = new Map<string, Layout>();
  private writers = new Map<string, Writer>();
  private layoutFailures = new Map<string, () => void>();
  private layoutRuns = new Map<string, Promise<void>>();
  private layoutTimers = new Map<string, ReturnType<typeof setTimeout>>();
  private listeners = new Set<() => void>();
  private unsubscribe: Array<() => void> = [];
  private api?: CanvasDesk;
  private report: (error: unknown) => void | (() => void);
  private generation = 0;
  private inputGeneration = 0;
  private activations = new Map<string, { pending: number; tail: Promise<void> }>();
  initialized = false;
  error?: unknown;

  constructor(report: WorkdeskClient['report']) { this.report = report; }
  subscribe = (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
  private notify() { for (const listener of this.listeners) listener(); }
  material(id: string) { return this.state.materials.find(material => material.id === id); }
  private writer(id: string) {
    let value = this.writers.get(id);
    if (!value) { value = { revision: this.material(id)?.contentRevision || 0, changed: 0, committed: 0, edit: 0, edited: false }; this.writers.set(id, value); }
    return value;
  }
  accept = (state: CanvasDeskState) => {
    if (!state || !Array.isArray(state.materials) || state.revision < this.state.revision
      || (state.revision === this.state.revision && (state.ownerRevision || 0) < (this.state.ownerRevision || 0))) return;
    this.state = state;
    for (const material of state.materials) {
      const writer = this.writers.get(material.id);
      if (writer && material.editingOwner !== undefined && material.editingOwner !== state.clientId) writer.claimId = undefined;
    }
    this.notify();
  };
  async start(api = window.nekoCanvasDesk) {
    this.stop(); this.api = api; this.initialized = false; this.error = undefined;
    const generation = this.generation, current = () => this.generation === generation && this.api === api;
    try {
      if (!api) throw Error('workdesk-unavailable');
      this.unsubscribe = [api.subscribe(state => { if (current()) this.accept(state); }), api.onCheckpoint(async request => {
        if (!current()) throw Error('client-stopped');
        if (request.id) {
          if (request.reason === 'claim') await this.activations.get(request.id)?.tail;
          await this.flush(request.id);
        } else await this.flushAll();
      })];
      const state = await api.getState();
      if (current()) { this.accept(state); this.error = undefined; }
    } catch (error) { if (current()) { this.error = error; this.report(error); } }
    finally { if (current()) { this.initialized = true; this.notify(); } }
  }
  stop() {
    this.generation++; this.api = undefined;
    for (const unsubscribe of this.unsubscribe) unsubscribe(); this.unsubscribe = [];
    for (const writer of this.writers.values()) { writer.claimId = undefined; if (writer.timer) clearTimeout(writer.timer); }
    for (const timer of this.layoutTimers.values()) clearTimeout(timer); this.layoutTimers.clear();
  }
  register(id: string, editor: MaterialEditor | null) {
    if (this.editors.get(id) === editor) return;
    // Editing permission does not make a replacement editor ready. Its first
    // activation must restore the retained content and session through claim().
    this.writer(id).ready = false;
    if (editor) this.editors.set(id, editor); else this.editors.delete(id);
    this.notify();
  }
  owns(id: string) {
    const material = this.material(id);
    const writer = this.writer(id);
    return !!writer.claimId && !!writer.ready && !writer.claiming && (!material?.editingOwner || material.editingOwner === this.state.clientId);
  }
  pending(id: string) { const writer = this.writers.get(id); return !!writer && writer.changed > writer.committed; }
  /** Reading state (scroll, selection, zoom) is not a draft: once the claim is lost it is dropped instead of conflicting. */
  private dropReadingState(writer: Writer) {
    if (writer.edit > writer.committed) return false;
    writer.committed = writer.changed; this.finishRetention(writer); return true;
  }
  private finishRetention(writer: Writer) {
    if (writer.committed >= writer.changed) { writer.clearFailure?.(); writer.clearFailure = undefined; }
    this.notify();
  }
  private checkEditor(writer: Writer) {
    // A remount starts from acknowledged bytes. It cannot supply the previous editor's draft.
    if (!writer.ready && writer.edit > writer.committed) throw Error('editor-unavailable');
  }
  async claim(id: string, focus = false, canFocus = () => true): Promise<CanvasMaterial> {
    const writer = this.writer(id);
    this.checkEditor(writer);
    if (this.pending(id) && (!writer.ready || !writer.claimId || (this.material(id)?.contentRevision ?? 0) > writer.revision)
      && !this.dropReadingState(writer)) throw Error('draft_conflict');
    if (writer.claiming) {
      const material = await writer.claiming;
      if (focus && canFocus()) await this.focusEditor(id, canFocus);
      return material;
    }
    const api = this.api;
    if (!api) throw Error('workdesk-unavailable');
    const generation = this.generation, ownerRevision = this.state.ownerRevision || 0;
    writer.claiming = (async () => {
      const result = await api.claim(id);
      if (this.generation !== generation || this.api !== api) throw Error('client-stopped');
      if (result.status !== 'success') throw Error(result.error);
      const current = this.material(id);
      if ((this.state.ownerRevision || 0) > ownerRevision && current?.editingOwner && current.editingOwner !== this.state.clientId)
        throw Error('stale_claim');
      this.checkEditor(writer);
      const reacquired = writer.claimId !== result.claimId;
      writer.claimId = result.claimId;
      const merged = { ...result.material, ...current,
        ...(result.material.contentRevision >= (current?.contentRevision ?? -1) ? {
          bytes: result.material.bytes, mime: result.material.mime, dirty: result.material.dirty,
          contentRevision: result.material.contentRevision, editorState: result.material.editorState,
          lastContentWriter: result.material.lastContentWriter } : {}),
        ...(result.material.layoutRevision >= (current?.layoutRevision ?? -1) ? {
          position: result.material.position, width: result.material.width, height: result.material.height,
          layoutRevision: result.material.layoutRevision } : {}), editingOwner: this.state.clientId };
      writer.revision = Math.max(writer.revision, merged.contentRevision);
      this.state = { ...this.state, materials: this.state.materials.map(material => material.id === id
        ? merged : material) };
      if (!this.pending(id) && (reacquired || !writer.ready || !current || current.lastContentWriter !== this.state.clientId
        || current.contentRevision !== merged.contentRevision)) {
        const editor = this.editors.get(id);
        writer.ready = false;
        await editor?.apply(merged);
        // A replacement registered during the restore has not been restored; leave it for its own activation.
        if (this.editors.get(id) !== editor) { this.notify(); return merged; }
      }
      writer.ready = true;
      this.notify(); return merged;
    })();
    let material: CanvasMaterial;
    try { material = await writer.claiming; } finally { writer.claiming = undefined; this.notify(); }
    if (focus && canFocus()) await this.focusEditor(id, canFocus);
    return material;
  }
  /**
   * Focus is best effort once the claim succeeded: its failure must not fail the activation,
   * and a stalled editor must not hold the activation queue for its whole request timeout.
   */
  private async focusEditor(id: string, canFocus: () => boolean) {
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      await Promise.race([this.editors.get(id)?.focus?.(() => canFocus() && this.owns(id)),
        new Promise<void>(resolve => { timer = setTimeout(resolve, FOCUS_WAIT_MS); })]);
    } catch { /* The claim stands. */ } finally { clearTimeout(timer); }
  }
  changed(id: string, edited = true) {
    const writer = this.writer(id); writer.changed++;
    if (edited) { writer.edited = true; writer.edit = writer.changed; }
    this.notify();
    if (writer.timer) clearTimeout(writer.timer);
    // Text input is retained immediately; frequent reading/selection changes are coalesced.
    if (edited) void this.flush(id).catch(() => {});
    else writer.timer = setTimeout(() => { writer.timer = undefined; void this.flush(id).catch(() => {}); }, 120);
  }
  async flush(id: string): Promise<void> {
    const writer = this.writer(id);
    if (writer.timer) { clearTimeout(writer.timer); writer.timer = undefined; }
    if (writer.running) return writer.running;
    if (!this.pending(id)) return;
    const api = this.api, generation = this.generation;
    const requireCurrent = () => { if (!api || this.api !== api || this.generation !== generation) throw Error('client-stopped'); };
    writer.running = (async () => {
      if (writer.claiming) await writer.claiming;
      this.checkEditor(writer);
      if (!writer.ready && this.dropReadingState(writer)) return;
      if (!writer.claimId) { if (this.dropReadingState(writer)) return; throw Error('draft_conflict'); }
      while (writer.changed > writer.committed) {
        requireCurrent();
        const version = writer.changed, editor = this.editors.get(id), material = this.material(id);
        if (!editor || !material || !this.api) throw Error('editor-unavailable');
        const claim = { claimId: writer.claimId!, baseRevision: writer.revision };
        let result;
        if (writer.edit <= writer.committed) {
          // Older hosts cannot retain metadata separately. Never write the document as a fallback.
          if (!api!.updateReadingState || !editor.readingState) { this.dropReadingState(writer); return; }
          const editorState = await editor.readingState();
          requireCurrent();
          if (writer.edit > version) continue;
          if (this.editors.get(id) !== editor) { this.dropReadingState(writer); return; }
          result = await api!.updateReadingState(id, { ...claim, editorState });
        } else {
          const content = await editor.snapshot();
          requireCurrent();
          if (this.editors.get(id) !== editor) throw Error('editor-unavailable');
          const limit = this.state.maxMaterialBytes;
          if (limit !== undefined && content.bytes.byteLength > limit) throw Error('canvas_material_too_large');
          result = await api!.updateContent(id, { ...claim,
            bytes: content.bytes, mime: content.mime, dirty: material.dirty || writer.edited, editorState: content.editorState });
        }
        requireCurrent();
        if (result.status !== 'success') {
          if (result.error === 'stale_claim' || result.error === 'content_conflict' || result.error === 'stale_content') {
            writer.claimId = undefined;
            if (this.dropReadingState(writer)) return;
            throw Error('draft_conflict');
          }
          throw Error(result.error);
        }
        this.accept(result.state);
        writer.revision = Math.max(writer.revision, result.material?.contentRevision ?? this.material(id)!.contentRevision);
        writer.committed = Math.max(writer.committed, version); this.finishRetention(writer);
      }
    })();
    // Report once per operation, even when input, release and a native checkpoint share it.
    try { await writer.running; }
    catch (error) {
      if (this.generation === generation) writer.clearFailure = this.report(error) || undefined;
      throw error;
    } finally { writer.running = undefined; }
  }
  async create(content: CanvasContent, point: { x: number; y: number }) {
    const api = this.api, generation = this.generation;
    if (!api) throw Error('workdesk-unavailable');
    const result = await api.create(content, { point });
    if (this.api !== api || this.generation !== generation) throw Error('client-stopped');
    if (result.status !== 'success') throw Error(result.error);
    this.accept(result.state); return result.material;
  }
  async fitLayout(id: string, layout: Layout, baseRevision: number) {
    const api = this.api, generation = this.generation;
    if (!api) throw Error('workdesk-unavailable');
    // Position-only movement can merge with a fit; a pending resize takes precedence.
    const pending = this.layouts.get(id);
    if (pending?.width !== undefined || pending?.height !== undefined) return { status: 'failed' as const, error: 'layout_conflict' };
    const result = await api.updateLayout(id, { ...layout, baseRevision });
    if (this.api !== api || this.generation !== generation) throw Error('client-stopped');
    if (result.status === 'success') this.accept(result.state);
    return result;
  }
  layout(id: string, next: Layout, immediate = false) {
    // Each immutable patch identifies the layout version awaiting acknowledgement.
    this.layouts.set(id, { ...this.layouts.get(id), ...next }); this.notify();
    const old = this.layoutTimers.get(id); if (old) clearTimeout(old);
    if (immediate) void this.flushLayout(id).catch(() => {});
    else this.layoutTimers.set(id, setTimeout(() => {
      this.layoutTimers.delete(id); void this.flushLayout(id).catch(() => {});
    }, 50));
  }
  async flushLayout(id: string): Promise<void> {
    const timer = this.layoutTimers.get(id); if (timer) clearTimeout(timer); this.layoutTimers.delete(id);
    const running = this.layoutRuns.get(id); if (running) return running;
    const api = this.api, generation = this.generation;
    const requireCurrent = () => { if (!api || this.api !== api || this.generation !== generation) throw Error('client-stopped'); };
    const operation = (async () => {
      while (this.layouts.has(id)) {
        requireCurrent();
        const layout = this.layouts.get(id)!;
        if (!this.api) throw Error('workdesk-unavailable');
        const result = await api!.updateLayout(id, layout);
        requireCurrent();
        if (result.status !== 'success') throw Error(result.error);
        this.accept(result.state);
        if (layout === this.layouts.get(id)) {
          this.layouts.delete(id);
          this.layoutFailures.get(id)?.(); this.layoutFailures.delete(id);
        }
        this.notify();
      }
    })();
    this.layoutRuns.set(id, operation);
    try { await operation; }
    catch (error) {
      if (this.generation === generation) {
        const clear = this.report(error);
        if (clear) this.layoutFailures.set(id, clear);
      }
      throw error;
    } finally { this.layoutRuns.delete(id); }
  }
  async flushAll() {
    await Promise.all([...this.writers.keys()].map(id => this.flush(id)));
    await Promise.all([...this.layouts.keys()].map(id => this.flushLayout(id)));
  }
  async prepare(id: string) { await this.claim(id); await this.flush(id); return this.material(id)!; }
  async exportCurrent(id: string): Promise<CanvasContent> {
    const generation = this.generation, api = this.api;
    const editor = this.editors.get(id);
    if (!api || !editor) throw Error('editor-unavailable');
    this.checkEditor(this.writer(id));
    const rescue = this.pending(id) && !this.writer(id).claimId;
    if (!rescue && await editor.available?.() === false) {
      const state = await api.getState();
      if (this.api !== api || this.generation !== generation) throw Error('client-stopped');
      this.accept(state);
      const retained = this.material(id);
      // A failed editor may export its acknowledged bytes, never substitute
      // those bytes for a local draft or another view's live editor content.
      if (!retained || this.pending(id) || (retained.editingOwner && retained.editingOwner !== state.clientId)) throw Error('editor-unavailable');
      return { name: retained.name, mime: retained.mime, bytes: new Uint8Array(retained.bytes).slice() };
    }
    // A rescue copy must remain possible when retaining the workdesk failed.
    // A different view still has to obtain the old owner's acknowledged draft.
    if (!rescue && !this.owns(id)) await this.claim(id);
    const current = () => this.api === api && this.generation === generation
      && (rescue ? this.pending(id) && !this.writer(id).claimId : this.owns(id));
    if (!current() || this.editors.get(id) !== editor) throw Error('stale_claim');
    const writer = this.writer(id), version = writer.changed;
    const content = await editor.snapshot();
    if (!current() || this.editors.get(id) !== editor)
      throw Error('stale_claim');
    // The draft stays protected until the caller confirms the copy was saved (exportSaved).
    writer.exported = rescue ? version : undefined;
    return { name: content.name, mime: content.mime, bytes: content.bytes.slice() };
  }
  /**
   * The rescue copy from exportCurrent was saved: release the conflicting draft it holds so the
   * next activation adopts the other view's content. Cancelled or failed saves keep the conflict.
   */
  exportSaved(id: string) {
    const writer = this.writers.get(id), version = writer?.exported;
    if (!writer || version === undefined) return;
    writer.exported = undefined;
    if (writer.claimId) return;
    // The editor still shows the rescued draft, so the next claim must restore the desk content
    // even when the desk revision and last writer did not change.
    writer.committed = Math.max(writer.committed, version);
    // The restored desk content is clean unless input arrived after the exported version.
    if (version >= writer.edit) { writer.edited = false; writer.ready = false; }
    this.finishRetention(writer);
  }
  activating(id: string) { return (this.activations.get(id)?.pending || 0) > 0; }
  cancelInput() { this.inputGeneration++; }
  /** Serialize view activation; native input transport belongs to the caller. */
  activate(id: string, action: (api: CanvasDesk, check: () => void) => Promise<void>, focus = true): Promise<void> {
    const api = this.api, generation = this.generation, inputGeneration = this.inputGeneration;
    if (!api) return Promise.reject(Error('client-stopped'));
    let activation = this.activations.get(id);
    if (!activation) { activation = { pending: 0, tail: Promise.resolve() }; this.activations.set(id, activation); }
    activation.pending++; this.notify();
    const current = () => {
      if (this.api !== api || this.generation !== generation) throw Error('stale_claim');
      if (this.inputGeneration !== inputGeneration) throw Error('input_cancelled');
    };
    const task = activation.tail.then(async () => {
      current(); await this.claim(id, focus, () => this.inputGeneration === inputGeneration);
      current(); if (!this.owns(id)) throw Error('stale_claim');
      await action(api, current); current();
    }).finally(() => { activation.pending--; this.notify(); });
    activation.tail = task.catch(() => {}); return task;
  }
}
