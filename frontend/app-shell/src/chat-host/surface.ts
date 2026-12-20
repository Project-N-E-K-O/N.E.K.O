/**
 * frontend/app-shell/src/chat-host/surface.ts
 * Domain orchestrator & registry wiring for `chat-host-surface`
 * (geometry-and-messages, message-bundle-actions-and-prompts,
 * minimize-and-idle-dock, minimized-yarn-ball, minimized-message-preview,
 * same-window-host, legacy-desktop-shim, user-avatar).
 *
 * Strictly zero top-level side effects: all runtime installation runs only when
 * `initChatHostSurfaceDomain()` executes via
 * `window.__NEKO_APP_SHELL__.initDomain('chat-host-surface')`.
 */

import type { AppShellRegistry } from '@neko/shared-contracts';
import { initGeometryAndMessages } from './geometry-and-messages';
import { initMessageBundleActionsAndPrompts } from './message-bundle-actions-and-prompts';
import { initMinimizeAndIdleDock } from './minimize-and-idle-dock';
import { initMinimizedYarnBall } from './minimized-yarn-ball';
import { initMinimizedMessagePreview } from './minimized-message-preview';
import { initSameWindowHost } from './same-window-host';
import {
    createLegacyDesktopShim,
    initLegacyDesktopShim,
    type LegacyDesktopShimApi,
    type LegacyDesktopShimConfig,
} from './legacy-desktop-shim';
import { initUserAvatar } from './user-avatar';

export const CHAT_HOST_SURFACE_DOMAIN = 'chat-host-surface' as const;
export const CHAT_HOST_SURFACE_REQUIRED_GLOBALS: readonly string[] = Object.freeze([]);

export function initChatHostSurfaceDomain(
    targetWindow?: unknown,
    targetDocument?: unknown,
): void {
    initGeometryAndMessages(targetWindow, targetDocument);
    initMessageBundleActionsAndPrompts(targetWindow, targetDocument);
    initMinimizeAndIdleDock(targetWindow, targetDocument);
    initMinimizedYarnBall(targetWindow, targetDocument);
    initMinimizedMessagePreview(targetWindow, targetDocument);
    initSameWindowHost(targetWindow, targetDocument);
    initLegacyDesktopShim(targetWindow, targetDocument);
    initUserAvatar(targetWindow);
}

export function registerChatHostSurfaceDomain(registry: AppShellRegistry): void {
    registry.registerDomain(CHAT_HOST_SURFACE_DOMAIN, {
        requiresGlobals: CHAT_HOST_SURFACE_REQUIRED_GLOBALS,
        init: () => {
            initChatHostSurfaceDomain();
        },
    });
}

export {
    createLegacyDesktopShim,
    initGeometryAndMessages,
    initLegacyDesktopShim,
    initMessageBundleActionsAndPrompts,
    initMinimizeAndIdleDock,
    initMinimizedMessagePreview,
    initMinimizedYarnBall,
    initSameWindowHost,
    initUserAvatar,
    type LegacyDesktopShimApi,
    type LegacyDesktopShimConfig,
};
