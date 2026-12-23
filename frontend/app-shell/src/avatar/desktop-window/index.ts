/**
 * frontend/app-shell/src/avatar/desktop-window/index.ts
 * Domain orchestrator & registry wiring for `avatar-ui-buttons-desktop-window`
 * (idle-desktop-window-gravity, idle-desktop-window-interactions,
 *  idle-desktop-window-top-edge, idle-desktop-window-edge-peek).
 *
 * Strictly zero top-level side effects.
 */

import type { AppShellRegistry } from '@neko/shared-contracts';
import { initIdleDesktopWindowEdgePeek } from './idle-desktop-window-edge-peek';
import { initIdleDesktopWindowGravity } from './idle-desktop-window-gravity';
import {
    initDesktopWindowDoorWalk,
    initDesktopWindowInteractionsCoordinator,
    initIdleDesktopWindowInteractions,
} from './idle-desktop-window-interactions';
import { initIdleDesktopWindowTopEdge } from './idle-desktop-window-top-edge';

export const AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN = 'avatar-ui-buttons-desktop-window' as const;
export const AVATAR_UI_BUTTONS_DESKTOP_WINDOW_REQUIRED_GLOBALS: readonly string[] = Object.freeze([
    '_createNekoIdleDragSampleSession',
    '_recordNekoIdleDragSample',
    '_getNekoIdleDragReleaseVelocity',
]);

export function initAvatarUiButtonsDesktopWindowDomain(): void {
    initIdleDesktopWindowGravity();
    initIdleDesktopWindowInteractions();
    initIdleDesktopWindowTopEdge();
    initIdleDesktopWindowEdgePeek();
}

export function registerAvatarUiButtonsDesktopWindowDomain(registry: AppShellRegistry): void {
    registry.registerDomain(AVATAR_UI_BUTTONS_DESKTOP_WINDOW_DOMAIN, {
        requiresGlobals: AVATAR_UI_BUTTONS_DESKTOP_WINDOW_REQUIRED_GLOBALS,
        init: initAvatarUiButtonsDesktopWindowDomain,
    });
}

export {
    initDesktopWindowDoorWalk,
    initDesktopWindowInteractionsCoordinator,
    initIdleDesktopWindowEdgePeek,
    initIdleDesktopWindowGravity,
    initIdleDesktopWindowInteractions,
    initIdleDesktopWindowTopEdge,
};
