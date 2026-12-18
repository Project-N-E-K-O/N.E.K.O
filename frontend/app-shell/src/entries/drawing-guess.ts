import { ensureAppShellRegistry } from '../runtime-registry';
import { initAppState } from '../foundation/app-state';

const registry = ensureAppShellRegistry();
registry.registerDomain('app-state', { init: initAppState });
