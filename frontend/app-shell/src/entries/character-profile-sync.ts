import { ensureAppShellRegistry } from '../runtime-registry';
import { registerCharacterProfileSyncDomain } from '../settings/character-profile-sync';

const registry = ensureAppShellRegistry();
registerCharacterProfileSyncDomain(registry);
