// Test-only entry. The production shell never exposes the mutable host context.
import { getChatHostContext, type ChatHostContext } from '../../frontend/app-shell/src/chat-host/context';
import { initChatHostSurfaceDomain } from '../../frontend/app-shell/src/chat-host/surface';
import { initMinimizedMessageView } from '../../frontend/app-shell/src/chat-host/minimized-message-view';

export function install(initial: ChatHostContext) {
    const context = getChatHostContext(window, initial);
    initChatHostSurfaceDomain();
    initMinimizedMessageView();
    return context;
}
