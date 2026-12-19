/**
 * One host per browsing context. All chat domains in a shell share this
 * module instance, including during the gap between React and visit startup.
 * Never publish incomplete host state on the page or across windows.
 */
import type { ChatSurfaceProtocolApi } from '@neko/shared-contracts/chat-surface-protocol';
import type { createChatSurfaceProtocol } from './bootstrap-01-surface-protocol';
import type { createChatShellStateMachine, LEASE_PRIORITIES } from './bootstrap-02-shell-state-machine';
import type {
    createChatWindowLaunchCoordinator, LAUNCH_SOURCE_PRIORITY, mergeLaunchIntents, normalizeLaunchIntent,
} from './bootstrap-03-launch-coordinator';
import type { ChatHostCoreParts } from './bootstrap-state-and-geometry';
import type { LocalChatHost } from './cat-local-chat';
import type { createGameLeaseBridge, GameLeaseBridgeApi } from './game-lease-bridge';
import type { ApiHost } from './host-contracts';
import type { BadgeBindings, GeometryBindings, IdleDockState, LayoutState } from './layout-contracts';
import type { createLegacyDesktopShim, LegacyDesktopShimApi } from './legacy-desktop-shim';
import type { MessageBindings } from './message-contracts';
import type { createStandaloneWindowAdapter, StandaloneWindowAdapterApi } from './standalone-window-adapter';
import type { VisitChatContext } from './visit-chat-types';
import type {
    VALID_HOST_KINDS, VALID_MINIMIZED_IMPLEMENTATIONS, isSameWindowHostKind, isValidMinimizedImplementation,
} from '@neko/shared-contracts/chat-surface-protocol';

interface BridgeBindings {
    SURFACE_PROTOCOL_VERSION: typeof import('@neko/shared-contracts/chat-surface-protocol').CHAT_SURFACE_PROTOCOL_VERSION;
    VALID_MINIMIZED_IMPLEMENTATIONS: typeof VALID_MINIMIZED_IMPLEMENTATIONS;
    VALID_HOST_KINDS: typeof VALID_HOST_KINDS;
    SHELL_LEASE_PRIORITIES: typeof LEASE_PRIORITIES;
    LAUNCH_SOURCE_PRIORITY: typeof LAUNCH_SOURCE_PRIORITY;
    isSameWindowHostKind: typeof isSameWindowHostKind;
    isValidMinimizedImplementation: typeof isValidMinimizedImplementation;
    isValidIncomingSnapshot(snapshot: unknown): boolean;
    normalizeLaunchIntent: typeof normalizeLaunchIntent;
    mergeLaunchIntents: typeof mergeLaunchIntents;
    createChatSurfaceProtocol: typeof createChatSurfaceProtocol;
    createChatShellStateMachine: typeof createChatShellStateMachine;
    createChatWindowLaunchCoordinator: typeof createChatWindowLaunchCoordinator;
    createGameLeaseBridge: typeof createGameLeaseBridge;
    createStandaloneWindowAdapter: typeof createStandaloneWindowAdapter;
    createLegacyDesktopShim: typeof createLegacyDesktopShim;
    surfaceProtocol: ChatSurfaceProtocolApi;
    shellStateMachine: ReturnType<typeof createChatShellStateMachine>;
    launchCoordinator: ReturnType<typeof createChatWindowLaunchCoordinator>;
    gameLeaseBridge: GameLeaseBridgeApi;
    standaloneWindowAdapter: StandaloneWindowAdapterApi;
    legacyDesktopShim: LegacyDesktopShimApi;
}

type FeatureBindings = Pick<LocalChatHost,
    'isCatLocalChatActive' | 'getCatLocalChatDisplayMessages' | 'submitCatLocalChatText'
> & Omit<VisitChatContext, 'renderWindow' | 'rollbackLastDraft' | 'clearPendingRollbackDraft'>;

type SurfaceBindings = LayoutState & IdleDockState & GeometryBindings & BadgeBindings;
type MessagePorts = Omit<MessageBindings, keyof BridgeBindings | keyof FeatureBindings | keyof SurfaceBindings>;
type Owners = BridgeBindings & FeatureBindings & SurfaceBindings & MessagePorts;
type ApiBindings = Omit<ApiHost, keyof Owners> & Owners;
export type ChatHostBindings = Omit<Required<ChatHostCoreParts>, keyof ApiBindings> & ApiBindings;

// Each installer contributes to the same object. The protocol and the launch
// coordinator also accept incomplete bindings in isolated windows.
export type ChatHostContext = Partial<ChatHostBindings>;

const contexts = new WeakMap<object, ChatHostContext>();

/** A later installer may provide a dependency after this closure is created. */
export function requireBinding<K extends keyof ChatHostBindings>(host: ChatHostContext, key: K) {
    const value = host[key];
    if (value == null) throw new Error('[chat-host] missing binding: ' + key);
    return value;
}

/** Narrow only the fields already supplied by an earlier installation step.
 * Null is a valid initial value for a timer target or a saved position. */
export function requireHostFields<K extends keyof ChatHostBindings>(
    host: ChatHostContext, ...keys: K[]
): asserts host is ChatHostContext & Required<Pick<ChatHostBindings, K>> {
    for (const key of keys) {
        if (host[key] === undefined) throw new Error('[chat-host] missing binding: ' + key);
    }
}

export function getChatHostContext(target: object, initial?: ChatHostContext): ChatHostContext {
    let context = contexts.get(target);
    if (!context) {
        context = initial ?? {};
        contexts.set(target, context);
    }
    return context;
}

/** Explicit factory dependencies stay local to the caller's instance. */
export function resolveChatHostContext(target: object, injected?: ChatHostContext): ChatHostContext {
    if (injected && typeof injected === 'object') return injected;
    return target && typeof target === 'object' ? getChatHostContext(target) : {};
}
