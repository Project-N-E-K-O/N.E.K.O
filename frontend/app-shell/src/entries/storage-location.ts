import { ensureAppShellRegistry } from '../runtime-registry';
import { registerStorageLocationDomain } from '../settings/register-domains';

const registry = ensureAppShellRegistry();
registerStorageLocationDomain(registry);
