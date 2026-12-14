export const MATERIAL_HEADER_HEIGHT = 36;

export interface CanvasHostState {
  active: boolean;
  context?: 'pet' | 'viewport';
  language?: string;
  supported?: boolean;
  error?: string;
  bounds?: { x: number; y: number; width: number; height: number };
  displays?: unknown[];
  avatarDisplayId?: string | number;
  documentEpoch?: number;
}

export interface CanvasHost {
  getState(): Promise<CanvasHostState>;
  setActive(active: boolean): Promise<CanvasHostState>;
  subscribe(listener: (state: CanvasHostState) => void): () => void;
  ready?(result: { ready: true; documentEpoch?: number } | { ready: false; error: string; documentEpoch?: number }): Promise<unknown>;
}

export type CanvasFileFailure = { status: 'failed'; error: string; maxBytes?: number };
export type CanvasFileResult = { status: 'success'; id: string; name: string; bytes: ArrayBuffer }
  | { status: 'cancelled' } | CanvasFileFailure;
export type CanvasImportItem = { index: number; name: string } &
  ({ status: 'success'; id: string } | CanvasFileFailure);
export type CanvasImportResult = ({ status: 'success' } | CanvasFileFailure) & { results?: CanvasImportItem[] };
export interface CanvasFiles {
  open(options?: { point?: { x: number; y: number } }): Promise<CanvasFileResult>;
  importFiles?(files: FileList | File[], options?: { point?: { x: number; y: number } }): Promise<CanvasImportResult>;
  exportCopy(file: { id?: string; name: string; bytes: ArrayBuffer | Uint8Array; mime?: string }): Promise<
    { status: 'success'; id: string; name: string; byteLength: number }
    | { status: 'cancelled' } | { status: 'failed'; error: string }>;
  /** Compatibility alias: this exports a copy; it never establishes a save target. */
  save?: CanvasFiles['exportCopy'];
}

export interface CanvasContent {
  name: string;
  mime: string;
  bytes: Uint8Array;
}

export interface CanvasMaterial {
  id: string;
  name: string;
  mime: string;
  kind: 'text' | 'image' | 'word' | 'file';
  bytes: ArrayBuffer;
  position: { x: number; y: number };
  width: number;
  height: number;
  dirty: boolean;
  contentRevision: number;
  layoutRevision: number;
  editorState?: unknown;
  lastContentWriter?: string;
  editingOwner?: string | null;
}
export interface CanvasView {
  x: number; y: number; zoom: number;
  bounds: { x: number; y: number; width: number; height: number };
}
export interface CanvasDeskState {
  maxMaterialBytes?: number;
  view?: CanvasView;
  revision: number;
  ownerRevision?: number;
  clientId?: string;
  materials: CanvasMaterial[];
}
export type DeskFailure = { status: 'failed'; error: string };
export type DeskResult = { status: 'success'; state: CanvasDeskState; material?: CanvasMaterial } | DeskFailure;
export interface CanvasDesk {
  create(content: { name: string; mime?: string; bytes: Uint8Array }, options?: { point?: { x: number; y: number } }): Promise<DeskResult>;
  getState(): Promise<CanvasDeskState>;
  subscribe(callback: (state: CanvasDeskState) => void): () => void;
  updateLayout(id: string, layout: { position?: { x: number; y: number }; width?: number; height?: number; baseRevision?: number }): Promise<DeskResult>;
  claim(id: string): Promise<{ status: 'success'; claimId: string; material: CanvasMaterial } | DeskFailure>;
  updateReadingState?(id: string, patch: { claimId: string; baseRevision: number; editorState: unknown }): Promise<DeskResult>;
  updateContent(id: string, content: { claimId: string; baseRevision: number; bytes: Uint8Array; mime?: string; dirty: boolean; editorState?: unknown }): Promise<DeskResult>;
  onCheckpoint(callback: (request: { id?: string; reason?: string }) => Promise<void>): () => void;
  replayGesture?(id: string, gesture: { points: Array<{ x: number; y: number }>; button: 'left'; modifiers?: string[]; frame?: boolean; clickCount?: number }): Promise<unknown>;
  replayWheel?(id: string, wheel: { x: number; y: number; deltaX: number; deltaY: number; modifiers: string[]; frame?: boolean }): Promise<unknown>;
}

declare global {
  interface Window {
    nekoCanvasHost?: CanvasHost;
    nekoCanvasFiles?: CanvasFiles;
    nekoCanvasDesk?: CanvasDesk;
  }
}
