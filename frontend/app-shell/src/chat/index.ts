import type { AppShellRegistry } from '@neko/shared-contracts';
import { init as initChatAdapter } from './app-chat-adapter.js';
import { init as initChatAvatarEditor } from './app-chat-avatar-editor';
import { init as initChatAvatarImage } from './app-chat-avatar-image';
import { init as initChatAvatarState } from './app-chat-avatar-state';
import { init as initChatAvatar } from './app-chat-avatar.js';
import { init as initChatExport } from './app-chat-export.js';
import { init as initChatTextUtils } from './app-chat-text-utils';
import { init as initReplyTail } from './app-reply-tail';
import { registerChatSyncDomain } from './chat-sync';

// Registration does not install globals or subscribe to browser events.
// The templates activate each domain at its original synchronous script slot.
export function registerChatDomains(registry: AppShellRegistry): void {
    registry.registerDomain('app-chat-adapter', { init: initChatAdapter });
    registry.registerDomain('app-chat-avatar-editor', { init: initChatAvatarEditor });
    registry.registerDomain('app-chat-avatar-image', { init: initChatAvatarImage });
    registry.registerDomain('app-chat-avatar-state', { init: initChatAvatarState });
    registry.registerDomain('app-chat-avatar', { init: initChatAvatar });
    registry.registerDomain('app-chat-export', { init: initChatExport });
    registry.registerDomain('app-chat-text-utils', { init: initChatTextUtils });
    registry.registerDomain('app-reply-tail', { init: initReplyTail });
    registerChatSyncDomain(registry);
}
