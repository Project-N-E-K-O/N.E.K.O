import type { AppShellRegistry } from '@neko/shared-contracts';
import { initMinimizedMessageView } from './minimized-message-view';
import { initCatLocalChatLexicon } from './cat-local-chat-lexicon';
import { initCatLocalChat } from './cat-local-chat';
import { initVisitChat } from './visit-chat';
import { initResizeDragAndApi } from './resize-drag-and-api';

export const CHAT_HOST_FEATURES_DOMAIN = 'chat-host-features' as const;
export const CHAT_HOST_API_DOMAIN = 'chat-host-api' as const;

export function initChatHostFeaturesDomain(): void {
    initMinimizedMessageView();
    initCatLocalChatLexicon();
    initCatLocalChat();
    initVisitChat();
}

export function registerChatHostInteractionDomains(registry: AppShellRegistry): void {
    registry.registerDomain(CHAT_HOST_FEATURES_DOMAIN, { init: initChatHostFeaturesDomain });
    // The persona panel and the home window's cat-world bridges must load
    // after visit chat is available and before we connect the host adapters.
    registry.registerDomain(CHAT_HOST_API_DOMAIN, { init: initResizeDragAndApi });
}
