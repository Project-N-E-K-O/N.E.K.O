/**
 * frontend/app-shell/src/chat-host/index.ts
 * Domain orchestrator & registry wiring for `chat-host-core`
 * (yarn-ball, bootstrap-01-surface-protocol, bootstrap-02-shell-state-machine,
 * bootstrap-03-launch-coordinator, bootstrap-state-and-geometry,
 * standalone-window-adapter, game-lease-bridge).
 *
 * Strictly zero top-level side effects: all runtime installation runs only when
 * `initChatHostCoreDomain()` executes via
 * `window.__NEKO_APP_SHELL__.initDomain('chat-host-core')`.
 */

import type { ChatHostContext } from './context';
import type { AppShellRegistry } from '@neko/shared-contracts';
import { initFaceTypingRelay } from './face-typing-relay';
import {
    createChatSurfaceProtocol,
    initBootstrapSurfaceProtocol,
    normalizeRect,
} from './bootstrap-01-surface-protocol';
import {
    HARD_VISIBILITY_SUPPRESSIONS,
    LEASE_PRIORITIES,
    createChatShellStateMachine,
    initBootstrapShellStateMachine,
} from './bootstrap-02-shell-state-machine';
import {
    LAUNCH_SOURCE_PRIORITY,
    createChatWindowLaunchCoordinator,
    initBootstrapLaunchCoordinator,
    mergeLaunchIntents,
    normalizeLaunchIntent,
} from './bootstrap-03-launch-coordinator';
import {
    CHAT_SURFACE_MODES,
    CHAT_SURFACE_MODE_SEQUENCE,
    initBootstrapStateAndGeometry,
} from './bootstrap-state-and-geometry';
import {
    createGameLeaseBridge,
    initGameLeaseBridge,
} from './game-lease-bridge';
import {
    ELECTRON_COLLAPSED_MAX_SIZE,
    createStandaloneWindowAdapter,
    initStandaloneWindowAdapter,
} from './standalone-window-adapter';
import {
    I_END,
    I_LAST,
    I_LOOP,
    NEKO_YARN_BALL,
    ROOT,
    R_LOOP,
    SPEC,
    buildTail,
    initYarnBall,
    smoothPath,
} from './yarn-ball';

export const CHAT_HOST_CORE_DOMAIN = 'chat-host-core' as const;
export const CHAT_HOST_CORE_REQUIRED_GLOBALS: readonly string[] = Object.freeze([]);

export function initChatHostCoreDomain(): ChatHostContext {
    initYarnBall();
    initBootstrapSurfaceProtocol();
    initBootstrapShellStateMachine();
    initBootstrapLaunchCoordinator();
    const parts = initBootstrapStateAndGeometry();
    initStandaloneWindowAdapter();
    initGameLeaseBridge();
    return parts;
}

export function registerChatHostCoreDomain(registry: AppShellRegistry): void {
    registry.registerDomain(CHAT_HOST_CORE_DOMAIN, {
        requiresGlobals: CHAT_HOST_CORE_REQUIRED_GLOBALS,
        init: () => {
            initChatHostCoreDomain();
            // 桌面版聊天窗口：把「正在输入」转给主窗口的表情层（主窗口里自动跳过）
            initFaceTypingRelay();
        },
    });
}

export {
    CHAT_SURFACE_MODES,
    CHAT_SURFACE_MODE_SEQUENCE,
    ELECTRON_COLLAPSED_MAX_SIZE,
    HARD_VISIBILITY_SUPPRESSIONS,
    I_END,
    I_LAST,
    I_LOOP,
    LAUNCH_SOURCE_PRIORITY,
    LEASE_PRIORITIES,
    NEKO_YARN_BALL,
    ROOT,
    R_LOOP,
    SPEC,
    buildTail,
    createChatShellStateMachine,
    createChatSurfaceProtocol,
    createChatWindowLaunchCoordinator,
    createGameLeaseBridge,
    createStandaloneWindowAdapter,
    initBootstrapLaunchCoordinator,
    initBootstrapShellStateMachine,
    initBootstrapStateAndGeometry,
    initBootstrapSurfaceProtocol,
    initGameLeaseBridge,
    initStandaloneWindowAdapter,
    initYarnBall,
    mergeLaunchIntents,
    normalizeLaunchIntent,
    normalizeRect,
    smoothPath,
};
