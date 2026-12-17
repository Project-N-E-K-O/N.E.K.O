/**
 * frontend/app-shell/src/avatar/cat-resource-registry/index.ts
 * Domain orchestrator & registry wiring for `cat-resource-registry`.
 *
 * Strictly zero top-level side effects.
 */

import type { AppShellRegistry } from '@neko/shared-contracts';
import {
    createNekoCatResourceRegistry,
    initCatResourceRegistry,
    type CatActionCapabilities,
    type CatAppearanceInsets,
    type CatResourceGroupId,
    type CatResourceSlotResult,
    type NekoCatResourceRegistryApi,
} from './cat-resource-registry';

export const CAT_RESOURCE_REGISTRY_DOMAIN = 'cat-resource-registry' as const;
export const CAT_RESOURCE_REGISTRY_REQUIRED_GLOBALS: readonly string[] = Object.freeze([]);

export function registerCatResourceRegistryDomain(registry: AppShellRegistry): void {
    registry.registerDomain(CAT_RESOURCE_REGISTRY_DOMAIN, {
        requiresGlobals: CAT_RESOURCE_REGISTRY_REQUIRED_GLOBALS,
        init: () => {
            initCatResourceRegistry();
        },
    });
}

export {
    createNekoCatResourceRegistry,
    initCatResourceRegistry,
    type CatActionCapabilities,
    type CatAppearanceInsets,
    type CatResourceGroupId,
    type CatResourceSlotResult,
    type NekoCatResourceRegistryApi,
};
