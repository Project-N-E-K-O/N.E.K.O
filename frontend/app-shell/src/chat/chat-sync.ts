import type { AppShellRegistry } from '@neko/shared-contracts';
import { init } from './app-chat-sync';

// Imported separately by the character-card page to keep chat UI and export code out.
export function registerChatSyncDomain(registry: AppShellRegistry): void {
    registry.registerDomain('app-chat-sync', { init });
}
