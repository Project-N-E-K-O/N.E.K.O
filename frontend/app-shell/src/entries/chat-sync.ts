import { ensureAppShellRegistry } from '../runtime-registry';
import { registerChatSyncDomain } from '../chat/chat-sync';

registerChatSyncDomain(ensureAppShellRegistry());
