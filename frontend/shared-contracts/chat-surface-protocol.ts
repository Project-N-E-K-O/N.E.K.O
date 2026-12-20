/**
 * Shared Chat Surface Protocol v1 contracts for `frontend/app-shell` and
 * `frontend/react-neko-chat`.
 *
 * Strictly zero top-level side effects and erasable TypeScript syntax so both
 * Vite/esbuild and Node built-in `stripTypeScriptTypes` (Tier 4) consume this
 * module cleanly.
 */

export const VALID_CHAT_SURFACE_MODES = Object.freeze(['full', 'compact', 'minimized'] as const);
export type ChatSurfaceMode = typeof VALID_CHAT_SURFACE_MODES[number];

export type RestorableChatSurfaceMode = 'full' | 'compact';

export type CompactChatState = typeof VALID_COMPACT_CHAT_STATES[number];

export type ChatSurfaceHostKind = 'pet' | 'screen' | 'game' | 'standalone';

export type MinimizedImplementation = typeof VALID_MINIMIZED_IMPLEMENTATIONS[number];

export type ChatSurfaceSuppressionReason =
  | 'hide-all'
  | 'user-closed'
  | 'drawing-guess'
  | 'auto-show-suppressed'
  | 'full-selected'
  | 'cat-playground-ball'
  | 'storage-gate';

export type ChatSurfaceLeaseOwner =
  | 'tutorial'
  | 'theater'
  | 'audio-message'
  | 'nekopower-ask'
  | 'game'
  | 'idle-dock';

export type ChatLaunchSource =
  | 'auto'
  | 'interpage'
  | 'nekopower-ask'
  | 'audio'
  | 'theater'
  | 'tutorial'
  | 'user';

export interface ChatSurfaceBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface ChatSurfaceCapabilities {
  readonly protocolVersion: number;
  readonly supportsSurfaceSnapshot: boolean;
  readonly supportsWorkAreaClamp: boolean;
  readonly supportsCrossWindowBus: boolean;
  readonly supportsRelativeCrop: boolean;
  readonly supportsHostDrag: boolean;
}

export interface ChatSurfaceOwnerLease {
  owner: string;
  leaseId?: string;
  desiredPresentation?: string;
  desiredCompactState?: CompactChatState | string;
  roundKey?: string;
  priority?: number;
  acquiredAt?: number;
  expiresAt?: number | null;
}

export interface ChatSurfaceSnapshot {
  protocolVersion?: number;
  seq: number;
  epoch?: number | string;
  hostSession?: string;
  reason?: string;
  visible?: boolean;
  renderActive?: boolean;
  visibility?: 'visible' | 'hidden' | 'parked-render';
  needsHostRoom?: boolean;
  surfaceMode?: ChatSurfaceMode | string;
  basePresentation?: string;
  compactPresentation?: string;
  effectiveSurfaceMode?: ChatSurfaceMode | string;
  minimizedImplementation?: MinimizedImplementation | null;
  suppressions?: readonly string[];
  ownerLease?: ChatSurfaceOwnerLease | null;
  // Present only on the requesting renderer’s accepted ball-click transition.
  ballRestore?: { rendererSession: string; clientSeq: number };
  activeGameRoute?: Record<string, unknown> | null;
  bounds?: ChatSurfaceBounds | null;
  workArea?: ChatSurfaceBounds | null;
  hostBounds?: ChatSurfaceBounds | null;
  hostKind?: ChatSurfaceHostKind | string | null;
  displayId?: string | null;
  zoomFactor?: number;
  geometrySeq?: number;
  viewportRevision?: number;
  committedViewportRevision?: number;
  initialMinimized?: boolean;
  hostDragActive?: boolean;
  timestamp?: number;
  [key: string]: unknown;
}

// Keep the existing extensible ChatSurfaceCommand for third-party callers.
// Known commands have separate types for each direction of the bridge.
export const CHAT_SURFACE_COMMAND_KINDS = Object.freeze([
  'get-snapshot',
  'request-open',
  'request-close',
  'request-surface-mode',
  'acquire-lease',
  'renew-lease',
  'release-lease',
  'reconcile-game-state',
  'request-bounds',
  'report-input-rects',
  'report-viewport-committed',
  'report-pointer-held',
  'client-capabilities',
] as const);
export type ChatSurfaceCommandKind = typeof CHAT_SURFACE_COMMAND_KINDS[number];

export const CHAT_RENDERER_COMMAND_KINDS = Object.freeze([
  'probe-tutorial-active',
  'capture-composer-screenshot',
  'compat-fade-out',
  'compat-fade-in',
  'focus-input',
  'toggle-minimize',
  'select-galgame-option',
  'toggle-voice-session',
  'toggle-screen-share',
  'trigger-screenshot',
  'toggle-mic-mute',
] as const);
export type ChatRendererCommandKind = typeof CHAT_RENDERER_COMMAND_KINDS[number];

export type ChatRendererCommand = { requestId: string } & (
  | { kind: 'compat-fade-in' | 'compat-fade-out'; durationMs?: number }
  | { kind: 'probe-tutorial-active' | 'focus-input' }
  | { kind: 'capture-composer-screenshot'; frameToken: string; documentId: string }
  | { kind: 'toggle-minimize'; onlyIfCollapsed?: boolean; frameToken?: string; documentId?: string }
  | { kind: 'select-galgame-option'; optionIndex: number }
  | {
      kind: 'toggle-voice-session' | 'toggle-screen-share' | 'trigger-screenshot' | 'toggle-mic-mute';
      // The Pet preload checks the document that received the shortcut.
      frameToken: string;
    }
);

export interface ChatSurfaceCommand {
  kind: string;
  protocolVersion?: number;
  clientSeq?: number;
  rendererSession?: string;
  // An audio restore may retry its own ID, never displace a different draft.
  onlyIfVacant?: boolean;
  [key: string]: unknown;
}

export interface ChatSurfaceCommandResult {
  accepted?: boolean;
  cached?: boolean;
  alreadyReported?: boolean;
  reason?: string;
  error?: unknown;
  snapshot?: ChatSurfaceSnapshot | null;
  [key: string]: unknown;
}

export interface ChatSurfaceGeometry {
  bounds: ChatSurfaceBounds | null;
  workArea: ChatSurfaceBounds | null;
  hostBounds: ChatSurfaceBounds | null;
  hostKind: ChatSurfaceHostKind | string | null;
  displayId: string | null;
  zoomFactor: number;
  viewportRevision: number | null;
  seq: number | null;
}

export interface ChatSurfaceSnapshotIngestResult {
  applied: boolean;
  reason?: string;
  snapshot?: ChatSurfaceSnapshot | null;
  machineResult?: Record<string, unknown> | null;
}

export interface ChatSurfaceProtocolStatus {
  connected: boolean;
  supported: boolean;
  snapshotDriven: boolean;
  capabilitiesReported: boolean;
  initialSnapshotRequested: boolean;
  lastSeenSeq: number;
  lastSeenEpoch: string | null;
  hostKind: ChatSurfaceHostKind | null;
}

export interface ChatSurfaceProtocolApi {
  readonly PROTOCOL_VERSION: number;
  readonly STATE_SNAPSHOT_DOM_EVENT: string;
  readonly VALID_MINIMIZED_IMPLEMENTATIONS: readonly MinimizedImplementation[];
  readonly VALID_HOST_KINDS: readonly ChatSurfaceHostKind[];
  readonly VALID_SUPPRESSION_REASONS: readonly ChatSurfaceSuppressionReason[];
  readonly VALID_COMPACT_CHAT_STATES: readonly CompactChatState[];
  isValidMinimizedImplementation(value: unknown): value is MinimizedImplementation;
  isValidIncomingSnapshot(snapshot: unknown): boolean;
  isSameWindowHostKind(hostKind: unknown): boolean;
  normalizeRect(raw: unknown): ChatSurfaceBounds | null;
  getDesktopChatSurface(): unknown;
  getCapabilities(): ChatSurfaceCapabilities;
  isSupported(): boolean;
  isSnapshotDriven(): boolean;
  supportsWorkAreaClamp(): boolean;
  getLatestSnapshot(): ChatSurfaceSnapshot | null;
  hasAuthoritativeSnapshot(): boolean;
  getHostKind(): ChatSurfaceHostKind | null;
  isSameWindowHost(): boolean;
  getGeometry(): Record<string, unknown> | null;
  ingestSnapshot(snapshot: unknown): ChatSurfaceSnapshotIngestResult;
  dispatchCommand(command?: ChatSurfaceCommand): Promise<ChatSurfaceCommandResult>;
  requestInitialSnapshotIfMissing(): Promise<ChatSurfaceCommandResult>;
  reportClientCapabilities(): Promise<ChatSurfaceCommandResult>;
  syncBounds(request?: Record<string, unknown>, options?: Record<string, unknown>): unknown;
  connect(): Promise<unknown[]>;
  subscribe(listener: (snapshot: ChatSurfaceSnapshot) => void): () => void;
  destroy(): void;
  getStatus(): ChatSurfaceProtocolStatus;
}

export const CHAT_SURFACE_PROTOCOL_VERSION = 1 as const;

export const CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT = 'neko:chat-surface-state-snapshot' as const;

// Current desktop senders use one page-drawn ball or one of the three Linux paths.
export const CURRENT_MINIMIZED_IMPLEMENTATIONS = Object.freeze([
  'same-window-page-ball',
  'native-wayland-self-ball',
  'external-ball-x11-dom-carrier',
  'external-ball-niri-shape-carrier',
] as const);

// Already shipped Windows and macOS desktops still send these v1 snapshots.
export const LEGACY_MINIMIZED_IMPLEMENTATIONS = Object.freeze([
  'external-ball-opacity-carrier',
  'external-ball-shape-carrier',
] as const);

export const VALID_MINIMIZED_IMPLEMENTATIONS = Object.freeze([
  ...CURRENT_MINIMIZED_IMPLEMENTATIONS,
  ...LEGACY_MINIMIZED_IMPLEMENTATIONS,
] as const);

export const VALID_HOST_KINDS: readonly ChatSurfaceHostKind[] = Object.freeze([
  'pet',
  'screen',
  'game',
  'standalone',
]);

export const VALID_SUPPRESSION_REASONS: readonly ChatSurfaceSuppressionReason[] = Object.freeze([
  'hide-all',
  'user-closed',
  'drawing-guess',
  'auto-show-suppressed',
  'full-selected',
  'cat-playground-ball',
  'storage-gate',
]);

export const VALID_COMPACT_CHAT_STATES = Object.freeze([
  'default',
  'options',
  'input',
] as const);

export function isValidMinimizedImplementation(value: unknown): value is MinimizedImplementation {
  return (
    typeof value === 'string'
    && (VALID_MINIMIZED_IMPLEMENTATIONS as readonly string[]).indexOf(value) >= 0
  );
}

/**
 * Cross-repo hard convention (V3-6):
 * Always determine same-window mode via `hostKind !== 'standalone'`
 * (never hardcode `hostKind === 'pet'`) so Phase 2 screen/game hosts
 * work with zero main-repo changes.
 */
export function isSameWindowHostKind(hostKind: unknown): boolean {
  return (
    typeof hostKind === 'string'
    && (VALID_HOST_KINDS as readonly string[]).indexOf(hostKind) >= 0
    && hostKind !== 'standalone'
  );
}
