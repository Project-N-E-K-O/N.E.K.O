import { ensureAppShellRegistry } from '../runtime-registry';
import { registerCharacterProfileSyncDomain } from '../settings/character-profile-sync';
import { registerChatSyncDomain } from '../chat/chat-sync';

const registry = ensureAppShellRegistry();
registerCharacterProfileSyncDomain(registry);
registerChatSyncDomain(registry);
