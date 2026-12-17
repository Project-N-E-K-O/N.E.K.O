/**
 * frontend/app-shell/src/avatar/home-extras/index.ts
 * Domain orchestrator & registry wiring for `avatar-ui-buttons-home-extras`
 * (collision-deformation, edge-peek-controller, cat-edge-lift, cat-art-input).
 *
 * Strictly zero top-level side effects.
 */

import type { AppShellRegistry } from '@neko/shared-contracts';
import { initCatArtInput } from './cat-art-input';
import { initCatEdgeLift } from './cat-edge-lift';
import { initCollisionDeformation } from './collision-deformation';
import { initEdgePeekController } from './edge-peek-controller';

export const AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN = 'avatar-ui-buttons-home-extras' as const;
export const AVATAR_UI_BUTTONS_HOME_EXTRAS_REQUIRED_GLOBALS: readonly string[] = Object.freeze([]);

export function initAvatarUiButtonsHomeExtrasDomain(): void {
    initCollisionDeformation();
    initEdgePeekController();
    initCatEdgeLift();
    initCatArtInput();
}

export function registerAvatarUiButtonsHomeExtrasDomain(registry: AppShellRegistry): void {
    registry.registerDomain(AVATAR_UI_BUTTONS_HOME_EXTRAS_DOMAIN, {
        requiresGlobals: AVATAR_UI_BUTTONS_HOME_EXTRAS_REQUIRED_GLOBALS,
        init: initAvatarUiButtonsHomeExtrasDomain,
    });
}

export {
    initCatArtInput,
    initCatEdgeLift,
    initCollisionDeformation,
    initEdgePeekController,
};
