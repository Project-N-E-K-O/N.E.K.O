import type { AppShellRegistry } from '@neko/shared-contracts';
import { init as initCharacterProfileSync } from './app-character-profile-sync';

export function registerCharacterProfileSyncDomain(registry: AppShellRegistry): void {
  registry.registerDomain('app-character-profile-sync', { init: initCharacterProfileSync });
}
