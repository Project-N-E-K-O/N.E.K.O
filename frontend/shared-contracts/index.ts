/**
 * Shared pure-TypeScript contracts across main-repo frontend packages
 * (`frontend/app-shell`, `frontend/react-neko-chat`, etc.).
 *
 * Keep this module strictly type-only (zero runtime code, zero side effects)
 * so consumers can import workspace types without pulling in runtime modules.
 */

export type {
  ChatSurfaceMode,
  ChatLaunchSource,
  ChatSurfaceBounds,
  ChatSurfaceCapabilities,
  ChatRendererCommand,
  ChatRendererCommandKind,
  ChatSurfaceCommand,
  ChatSurfaceCommandKind,
  ChatSurfaceCommandResult,
  ChatSurfaceGeometry,
  ChatSurfaceHostKind,
  ChatSurfaceLeaseOwner,
  ChatSurfaceOwnerLease,
  ChatSurfaceProtocolApi,
  ChatSurfaceProtocolStatus,
  ChatSurfaceSnapshot,
  ChatSurfaceSnapshotIngestResult,
  ChatSurfaceSuppressionReason,
  CompactChatState,
  MinimizedImplementation,
  RestorableChatSurfaceMode,
} from './chat-surface-protocol';

export type AvatarKind = 'live2d' | 'vrm' | 'mmd' | 'pngtuber';
export type { LifePlan, LifeSnapshot, LifeAction, LifeMemoryArticle } from './life-surface';

/**
 * Known Strangler Fig domain identifiers registered on `window.__NEKO_APP_SHELL__`.
 * Kept open with `(string & {})` so downstream PRs can introduce scoped domains
 * without breaking type compatibility.
 */
export type AppShellDomainName =
  | 'interpage'
  | 'ui'
  | 'websocket'
  | 'chat-host-core'
  | 'chat-host-surface'
  | 'chat-host'
  | 'minimized-message-view'
  | 'cat-resource-registry'
  | 'avatar-ui-buttons-base'
  | 'avatar-ui-buttons-home-extras'
  | 'avatar-ui-buttons-desktop-window'
  | 'pet-all'
  | 'chat-all'
  | (string & {});

export interface AppShellDomainDefinition {
  /**
   * Global property names on `window` (or `globalThis`) that must be non-nullish
   * before `init()` runs. Checked eagerly by `initDomain()`.
   */
  readonly requiresGlobals?: readonly string[];
  /**
   * Idempotent domain initializer executed at the exact legacy `<script>` slot
   * via `/static/dist/app-shell/init.js` (`data-init-domain="..."`).
   */
  init(): void;
}

export interface AppShellRegistry {
  registerDomain(name: AppShellDomainName, definition: AppShellDomainDefinition): void;
  initDomain(name: AppShellDomainName): boolean;
  hasDomain(name: AppShellDomainName): boolean;
  isDomainInitialized(name: AppShellDomainName): boolean;
  listRegisteredDomains(): string[];
  listInitializedDomains(): string[];
}

export interface AppShellDomainBundleEntry {
  /** Repo-relative POSIX path to the built IIFE bundle registering this domain. */
  readonly bundle: string;
  /** Optional repo-relative POSIX path to the zero-inline external init script. */
  readonly initScript?: string;
  /** Optional globals required before this domain initializes. */
  readonly requiresGlobals?: readonly string[];
}

export interface AppShellDirectorySourceEntry {
  /** Single domain name initialized when loading this legacy directory. */
  readonly domain?: string;
  /** Ordered list of domain names when a legacy directory maps to multiple domains. */
  readonly domains?: readonly string[];
  /** Repo-relative POSIX path to the built IIFE bundle for Playwright injection. */
  readonly bundle: string;
  /** Optional repo-relative POSIX path to the zero-inline external init script. */
  readonly initScript?: string;
  /** Ordered repo-relative POSIX paths to migrated TypeScript source files. */
  readonly sources: readonly string[];
  /** Optional globals required before initializing this directory's domain(s). */
  readonly requiresGlobals?: readonly string[];
}

export interface AppShellDomainSourcesManifest {
  readonly version: 1;
  /** Map from registered domain name to its built bundle metadata. */
  readonly domains: Readonly<Record<string, AppShellDomainBundleEntry>>;
  /** Map from legacy directory path (e.g. `static/app/app-interpage`) to migrated sources & bundle. */
  readonly directories: Readonly<Record<string, AppShellDirectorySourceEntry>>;
  /** Map from legacy single-file path to migrated TypeScript source path. */
  readonly files: Readonly<Record<string, string>>;
}

export interface AppShellWindowAugmentation {
  __NEKO_APP_SHELL__?: AppShellRegistry;
}
